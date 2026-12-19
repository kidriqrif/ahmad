"""`ahmad-voice run`: press the hotkey, talk, hear Ahmad.

The daemon holds a system-wide Windows hotkey. It is press-to-start, and Silero VAD decides when you've
finished. The mic is open only inside a turn. After Ahmad answers, the mic
stays open for a short follow-up window; those turns are sent as unverified, so they can never loosen
anything. Once it has learnt your voice (see voiceprint.py), only you are answered, key or no key.
Pressing the hotkey while Ahmad is talking cuts him off and listens again.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Callable

import numpy as np

from ahmad.intents import is_kill
from ahmad.speakable import chunks
from ahmad.voice.audio import EARCONS, OUT_RATE, mic_source
from ahmad.voice.client import CoreClient
from ahmad.voice.hotkey import TALK_KEY, Hotkey, HotkeyTaken
from ahmad.voice.speech import Ears, Mouth

FIRST_WORDS = 6.0  # after a key press, how long to wait for you to start talking
FOLLOW_UP = 8.0
CANT_REACH = "I can't reach my core right now. Try again in a minute."
NOT_YOU = "Sorry, I only answer my owner."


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
        mine: Callable[[np.ndarray, bool], bool] = lambda audio, verified: True,  # the speaker check
    ):
        self.ears, self.mouth, self.sink, self.core, self.source = ears, mouth, sink, core, source
        self.mine = mine
        self.end_silence = end_silence  # seconds of quiet that end a turn
        self.current: asyncio.Task | None = None
        self.switching = asyncio.Lock()  # one conversation at a time, even if the hotkey is mashed
        self.marks: dict[str, float] = {}
        self.dry: list[float] = []  # seconds the speaker sat silent, waiting for the next sentence
        self.halts = 0  # bumped by "stop everything", so a reminder held back here is dropped, not said
        self.presses: set[asyncio.Task] = set()  # hotkey presses still being acted on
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
        self.marks, self.dry = {"captured": time.monotonic()}, []
        if audio is None:
            log("turn: heard nothing")
            if verified:
                await self.earcon("nothing", wait=True)
            return False
        await self.earcon("heard")
        mine, text = await asyncio.gather(  # side by side, so the check adds no wait
            asyncio.to_thread(self.mine, audio, verified),
            asyncio.to_thread(self.ears.transcribe, audio, verified),
        )
        self.marks["transcribed"] = time.monotonic()
        if not text:
            if verified:
                await self.earcon("nothing", wait=True)
            return False
        if not mine and not is_kill(text):  # anyone may stop him. Returning False closes the mic
            if verified:  # after a key press say why: a tone alone sounds like a mic that heard nothing
                await self.sink.play(await self.speak(NOT_YOU))
                await self.sink.done()
            else:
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
                async for line in self.core.ask(text, verified, voice=True):
                    self.on_said(line)
                    for s in chunks(line):
                        await q.put(await self.speak(s))
            finally:
                await q.put(None)

        producer = asyncio.create_task(produce())  # synthesise the next sentence while this one plays
        play_end = 0.0  # when the audio handed over so far will have been heard
        try:
            while (samples := await q.get()) is not None:
                now = time.monotonic()
                self.marks.setdefault("first_audio", now)
                if play_end and now > play_end:
                    self.dry.append(now - play_end)  # the next sentence was not ready in time
                play_end = max(now, play_end) + len(samples) / OUT_RATE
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
            if self.dry:
                n, total, worst = len(self.dry), sum(self.dry), max(self.dry)
                log(f"turn: speech broke off {n}x, {total:.1f}s in all, longest {worst:.1f}s")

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
            for s in chunks(text):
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

    def pressed(self) -> None:
        """The hotkey: cut off whatever is going on and listen."""
        t = asyncio.create_task(self.interrupt_and(self.conversation()))
        self.presses.add(t)
        t.add_done_callback(self.presses.discard)

    async def serve(self, key: str = TALK_KEY) -> None:
        loop = asyncio.get_running_loop()
        try:
            with Hotkey(key, lambda: loop.call_soon_threadsafe(self.pressed)):
                log(f"ready: press {key} to talk")
                await asyncio.gather(self.keep_core(), self.alerts())
        except HotkeyTaken as e:
            raise SystemExit(f"{e}. Is ahmad-voice already running? Set AHMAD_HOTKEY to use another.") from e
