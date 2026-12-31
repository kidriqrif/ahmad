"""`ahmad-voice run`: press the hotkey (or say "hey Jarvis"), talk, hear Ahmad.

The daemon holds a system-wide Windows hotkey, and Silero VAD decides when you've finished. Outside a
conversation the mic is open only while it waits for the wake word (wake.py), and only once it has learnt your
voice; the audio is checked and dropped. After Ahmad answers, the mic stays open for a short follow-up window;
those turns are sent as unverified, so they can never loosen anything. A turn started by the wake word is
unverified too: only the key press counts as you being at the laptop. Once it has learnt your voice (see
voiceprint.py), only you are answered, key or no key. Pressing the hotkey while Ahmad is talking cuts him off
and listens again.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import numpy as np

from ahmad import agents, skills
from ahmad.intents import (
    is_kill,
    match_command,
    match_fact,
    match_name,
    match_reply,
    match_rule,
    normalise,
    split_override,
)
from ahmad.speakable import chunks
from ahmad.voice.audio import EARCONS, OUT_RATE, mic_source
from ahmad.voice.client import CoreClient
from ahmad.voice.dimmer import Dimmer
from ahmad.voice.hotkey import TALK_KEY, Hotkey, HotkeyTaken
from ahmad.voice.speech import Ears, Groq, Mouth
from ahmad.voice.wake import Detector

FIRST_WORDS = 6.0  # after a key press, how long to wait for you to start talking
FOLLOW_UP = 8.0
SAY_AGAIN = 60.0  # seconds before a reminder that could not be played is tried again
CANT_REACH = "I can't reach my core right now. Try again in a minute."
NOT_YOU = "Sorry, I only answer my owner."
WAKE_OFF = "wake_off"  # in the voice folder: the wake word was turned off by voice, and stays off
_OFF = re.compile(r"^(?:(?:turn|switch) off|stop listening for) (?:the )?wake ?word$")
_ON = re.compile(r"^(?:(?:turn|switch) on|start listening for) (?:the )?wake ?word$")
_CALLS = re.compile(r"\b(?:call|ring|phone|wake) me\b")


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
        self.dimmer: Dimmer | None = None
        # the wake word: a detector, whether the voice has been learnt (no guest can start a turn before
        # that), and the folder whose wake_off file the owner's "turn off the wake word" leaves
        self.wake: Detector | None = None
        self.wake_ready: Callable[[], bool] = lambda: True
        self.wake_dir: Path | None = None
        self.online: Groq | None = None  # hears better than the laptop, once the laptop has heard something
        # whether this turn may be sent to it
        self.may_leave: Callable[[np.ndarray, bool], bool] = lambda audio, verified: False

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
        if self.online and mine and text and not self.kept(text) and self.may_leave(audio, verified):
            # after the voice check, so that nobody else's voice leaves the laptop
            better = await self.online(audio, verified)
            if better is not None and not self.loosens(better):
                text = better
        self.marks["transcribed"] = time.monotonic()
        if not text:
            if verified:
                await self.earcon("nothing", wait=True)
            return False
        # anyone may stop him, and anyone may switch the wake word off (it only closes a door).
        # "On" is not let through here: it needs the owner's voice and the key.
        if not mine and not is_kill(text) and not _OFF.match(normalise(text)):  # False closes the mic
            if verified:  # after a key press say why: a tone alone sounds like a mic that heard nothing
                await self.sink.play(await self.speak(NOT_YOU))
                await self.sink.done()
            else:
                await self.earcon("nothing", wait=True)
            return False
        self.on_heard(text)
        if (said := self.wake_switch(text, verified)) is not None:
            await self.tell(said)
            return True
        if is_kill(text):  # core holds reminders while halted; drop the ones held back here too
            self.halts += 1
            while not self.core.alerts.empty():
                self.core.alerts.get_nowait()
        await self.reply(text, verified)
        return True

    @staticmethod
    def kept(text: str) -> bool:
        """Acted on as the laptop heard it, with no wait: a stop, "keep it local", and what Groq may
        not ask for by itself."""
        return is_kill(text) or split_override(text)[0] == "local" or Voice.loosens(text)

    @staticmethod
    def loosens(text: str) -> bool:
        """What counts only if the laptop itself heard it: what approves, resumes or allows something, tells
        him about the owner, sets a call, undoes (it may bring a call back), switches the wake word, or needs
        the key in core. Not so a laptop job, which core and hands check at every step, or a stop."""
        cmd, n = match_command(text), normalise(text)
        return bool(
            match_reply(text)
            or match_rule(text)
            or match_name(text) is not None
            or match_fact(text)
            or (cmd and (cmd.loosens or cmd.name == "undo"))
            or _CALLS.search(n)
            or ((a := skills.match(n, raw=text)) and skills.needs_key(a))
            or agents.match(n, text)
            or _OFF.match(n)
            or _ON.match(n)
        )

    async def tell(self, text: str) -> None:
        await self.sink.play(await self.speak(text))
        await self.sink.done()

    def wake_switch(self, text: str, verified: bool) -> str | None:
        """ "Turn off the wake word" / "turn it on": answered here, never sent to core. Off is open to anyone
        (it only closes a door); on needs the key, because it opens the mic when nobody is pressing it."""
        n = normalise(text)
        if _OFF.match(n):
            if self.wake_dir:
                (self.wake_dir / WAKE_OFF).touch()
            return "Okay, I've stopped listening for the wake word. The key still works."
        if _ON.match(n):
            if not verified:
                return "I can only turn that on when I'm sure it's you. Press the key and say it again."
            if self.wake is None or self.wake_dir is None:
                return "The wake word isn't installed on this laptop, so I can't."
            (self.wake_dir / WAKE_OFF).unlink(missing_ok=True)
            return "Okay, I'm listening for hey Jarvis again."
        return None

    async def reply(self, text: str, verified: bool) -> None:
        q: asyncio.Queue[np.ndarray | None] = asyncio.Queue()

        async def produce() -> None:
            try:
                if not self.core.connected:
                    await q.put(await self.speak(CANT_REACH))
                    return
                first = True
                async for line in self.core.ask(text, verified):
                    self.on_said(line)
                    for s in chunks(line, soon=first):
                        await q.put(await self.speak(s))
                    first = False
            except ConnectionError:  # core went away: half an answer must not pass for a whole one
                await q.put(await self.speak(CANT_REACH))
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

    async def conversation(self, verified: bool = True) -> None:
        try:
            if await self.turn(verified=verified):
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
        except OSError as e:  # no output device: core has marked it delivered, so it is ours to keep
            log(f"reminder not played ({e!r}); trying again in {SAY_AGAIN:.0f}s")
            t = asyncio.create_task(self.again(text, self.halts))
            self.presses.add(t)
            t.add_done_callback(self.presses.discard)
        finally:
            self.sink.stop()

    async def again(self, text: str, halts: int) -> None:
        """Queue a reminder that could not be played once more. "Stop everything" said here drops it; while
        core is halted from the window or by text, it waits."""
        while self.halts == halts:
            await asyncio.sleep(SAY_AGAIN)
            data = await self.core.dash()
            if self.halts == halts and not (data and data["core"]["halted"]):
                self.core.alerts.put_nowait(text)
                return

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

    def busy(self) -> bool:
        return self.current is not None and not self.current.done()

    def wake_on(self) -> bool:
        off = self.wake_dir is not None and (self.wake_dir / WAKE_OFF).exists()
        return self.wake is not None and not off and self.wake_ready()

    async def watch(self) -> bool:
        """Hold the mic until the wake word is heard (True), or until a key press, an announcement or the off
        switch needs it: then it is closed within one 32 ms chunk, before a conversation opens its own."""
        self.wake.reset()
        mic = self.source()
        try:
            async for chunk in mic:
                if self.busy() or not self.wake_on():
                    return False
                if self.wake.feed(chunk):
                    return True
        finally:
            await mic.aclose()
        return False

    async def listen_for_wake(self) -> None:
        failed = False
        while True:
            if self.busy() or not self.wake_on():
                await asyncio.sleep(0.25)
                continue
            try:
                heard = await self.watch()
                failed = False
            except Exception as e:  # no mic, or the detector fell over: it is optional, so the key must go on
                if not failed:  # the class only: never audio or scores. CancelledError is not an Exception
                    log(f"wake word: stopped for now ({e.__class__.__name__}); trying again")
                failed = True
                await asyncio.sleep(5)
                continue
            if heard:
                log("wake: heard")  # nothing else: no audio, no score
                await self.interrupt_and(self.conversation(verified=False))

    def pressed(self) -> None:
        """The hotkey: cut off whatever is going on and listen."""
        t = asyncio.create_task(self.interrupt_and(self.conversation()))
        self.presses.add(t)
        t.add_done_callback(self.presses.discard)

    async def may_dim(self) -> bool | None:
        """Whether the owner left the dimming on. Without core nobody knows: None."""
        data = await self.core.dash()
        return data["ahmad"]["habits"].get("dim") if data else None

    async def serve(self, key: str = TALK_KEY) -> None:
        loop = asyncio.get_running_loop()
        try:
            with Hotkey(key, lambda: loop.call_soon_threadsafe(self.pressed)):
                log(f"ready: press {key} to talk")
                jobs = [self.keep_core(), self.alerts(), self.listen_for_wake()]
                await asyncio.gather(*jobs, *([self.dimmer.run()] if self.dimmer else []))
        except HotkeyTaken as e:
            raise SystemExit(f"{e}. Is ahmad-voice already running? Set AHMAD_HOTKEY to use another.") from e
