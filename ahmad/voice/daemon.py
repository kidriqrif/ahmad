"""`ahmad-voice run`: press the hotkey, talk, hear Ahmad.

A GNOME keybinding runs `ahmad-voice trigger`, which pokes this daemon through a socket in
$XDG_RUNTIME_DIR (Wayland gives apps no global key-release events, so it is press-to-start and Silero
VAD decides when you've finished). The mic is open only inside a turn. After Ahmad answers, the mic
stays open for a short follow-up window; those turns are sent as unverified, so they can never loosen
anything. Pressing the hotkey while Ahmad is talking cuts him off and listens again.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import numpy as np

from ahmad.intents import is_kill
from ahmad.speakable import sentences
from ahmad.voice.audio import EARCONS, mic_source
from ahmad.voice.client import TRIGGER, CoreClient, trigger
from ahmad.voice.speech import Ears, Mouth

FIRST_WORDS = 6.0  # after a key press, how long to wait for you to start talking
FOLLOW_UP = 8.0
CANT_REACH = "I can't reach my core right now. Try again in a minute."


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


class Voice:
    def __init__(
        self,
        ears: Ears,
        mouth: Mouth,
        sink,
        core: CoreClient,
        source: Callable[[], AsyncIterator[np.ndarray]] = mic_source,
        end_silence: float = 0.8,
    ):
        self.ears, self.mouth, self.sink, self.core, self.source = ears, mouth, sink, core, source
        self.end_silence = end_silence  # seconds of quiet that end a turn
        self.current: asyncio.Task | None = None
        self.switching = asyncio.Lock()  # one conversation at a time, even if the hotkey is mashed
        self.marks: dict[str, float] = {}
        self.halts = 0  # bumped by "stop everything", so a reminder held back here is dropped, not said
        self.on_heard: Callable[[str], None] = lambda text: None
        self.on_said: Callable[[str], None] = lambda text: None

    async def earcon(self, name: str, wait: bool = False) -> None:
        await self.sink.play(EARCONS[name])
        if wait:  # let it finish before the mic opens, so we don't hear ourselves
            await self.sink.done()

    async def speak(self, text: str) -> np.ndarray:
        return await asyncio.to_thread(self.mouth.speak, text)

    async def turn(
        self, verified: bool = True, start_timeout: float = FIRST_WORDS, cue: str = "listen"
    ) -> bool:
        """One exchange. True if Ahmad answered something, so a follow-up window makes sense."""
        await self.earcon(cue, wait=True)
        audio = await self.ears.capture(self.source(), start_timeout, self.end_silence)
        self.marks = {"captured": time.monotonic()}
        if audio is None:
            log("turn: heard nothing")
            if verified:
                await self.earcon("nothing", wait=True)
            return False
        await self.earcon("heard")
        text = await asyncio.to_thread(self.ears.transcribe, audio, verified)
        self.marks["transcribed"] = time.monotonic()
        if not text:
            if verified:
                await self.earcon("nothing", wait=True)
            return False
        self.on_heard(text)
        if is_kill(text):  # core holds reminders while halted; drop the ones held back here too
            self.halts += 1
            while not self.core.alerts.empty():
                self.core.alerts.get_nowait()
        await self.reply(text, verified)
        return True

    async def reply(self, text: str, verified: bool) -> None:
        q: asyncio.Queue[np.ndarray | None] = asyncio.Queue()

        async def produce() -> None:
            try:
                if not self.core.connected:
                    await q.put(await self.speak(CANT_REACH))
                    return
                async for line in self.core.ask(text, verified):
                    self.on_said(line)
                    for s in sentences(line):
                        await q.put(await self.speak(s))
            finally:
                await q.put(None)

        producer = asyncio.create_task(produce())  # synthesise the next sentence while this one plays
        try:
            while (samples := await q.get()) is not None:
                self.marks.setdefault("first_audio", time.monotonic())
                await self.sink.play(samples)
            await self.sink.done()
            await producer  # surface its errors
        finally:
            producer.cancel()

    async def conversation(self) -> None:
        try:
            if await self.turn():
                self.log_marks()
                while await self.turn(verified=False, start_timeout=FOLLOW_UP, cue="follow"):
                    self.log_marks()
        except (ConnectionError, OSError) as e:
            log(f"turn failed: {e!r}")
        finally:
            self.sink.stop()

    def log_marks(self) -> None:
        m = self.marks
        if "transcribed" in m and "first_audio" in m:  # timings only: transcripts stay out of the journal
            stt, first = m["transcribed"] - m["captured"], m["first_audio"] - m["captured"]
            log(f"turn: stt {stt:.2f}s, first audio {first:.2f}s")

    async def interrupt_and(self, coro) -> None:
        """Stop whatever is playing or listening (barge-in), then start coro."""
        async with self.switching:
            old = self.current
            if old and not old.done():
                old.cancel()
                await asyncio.gather(old, return_exceptions=True)
            self.sink.stop()
            self.current = asyncio.create_task(coro)

    async def announce(self, text: str) -> None:
        try:
            await self.earcon("alert")
            for s in sentences(text):
                await self.sink.play(await self.speak(s))
            await self.sink.done()
        except asyncio.CancelledError:
            self.core.alerts.put_nowait(text)  # cut off by the hotkey: say it again once that's over
            raise
        finally:
            self.sink.stop()

    async def alerts(self) -> None:
        while True:
            text = await self.core.alerts.get()
            halts, task = self.halts, None
            while task is None:
                async with self.switching:  # checked under the lock, so a hotkey turn can't slip in between
                    if self.halts != halts:
                        break  # "stop everything" was said while this waited
                    if self.current is None or self.current.done():
                        self.current = task = asyncio.create_task(self.announce(text))
                        break
                    busy = self.current
                await asyncio.wait({busy})  # never talk over a conversation; wait, then look again
            if task:
                await asyncio.wait({task})

    async def keep_core(self) -> None:
        delay = 1.0
        while True:
            if not self.core.connected:
                try:
                    await self.core.connect(alerts=True)
                    log("connected to core")
                    delay = 1.0
                except OSError as e:
                    log(f"core unreachable ({e.strerror or e}); retrying in {delay:.0f}s")
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)
                    continue
            await asyncio.sleep(1)

    async def on_trigger_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(asyncio.TimeoutError, ConnectionError):
            cmd = (await asyncio.wait_for(reader.readline(), 2)).strip()
            if cmd in (b"trigger", b"ping"):
                if cmd == b"trigger":
                    await self.interrupt_and(self.conversation())
                writer.write(b"ok\n")
                await writer.drain()
        writer.close()

    async def serve(self, path: Path = TRIGGER) -> None:
        if trigger(path, b"ping"):  # ping, not trigger: never start a turn in the other daemon
            raise SystemExit("ahmad-voice is already running")
        path.unlink(missing_ok=True)
        old = os.umask(0o177)  # socket mode 600: only the owner can poke it
        try:
            srv = await asyncio.start_unix_server(self.on_trigger_conn, path)
        finally:
            os.umask(old)
        log(f"ready: hotkey runs `ahmad-voice trigger` ({path})")
        async with srv:
            await asyncio.gather(srv.serve_forever(), self.keep_core(), self.alerts())
