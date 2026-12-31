"""Two-way phone calls, core side (spec/SPEC-calls.md). When the owner answers the ring for an approval, a
child process (ahmad.core.callproc) speaks and listens. This module starts that child, talks to it in JSON
lines (ahmad.core.callproto), reads out the question, gives what the owner says to the assistant, says the
answer, and keeps the audit rows.

The rules this code exists to keep:
- The call counts as the owner while Assistant.phone_trusted(), else it is no verified speaker. A yes answers
  only what Ahmad has just asked on this call: one approval or, on a trusted phone, his offer to stop asking.
  Nothing the laptop has open can be answered by it.
- A turn runs in a task of its own. If the call ends first, the task still finishes and its answer is held for
  the laptop. An answer is either heard through or held. A halt from outside cancels both.
- This module never logs, audits or puts in an exception what was said by either side, and writes it down only
  when an answer is held for the laptop. What a request does, the assistant stores and audits as usual.
- Every answer is said on the call, private ones too (owner, 2026-12-23).
- One process holds the ringer session at a time: place() holds ringer.lock until the child is gone, and the
  fallback ring runs inside that same lock. Core imports no speech, telephony or Telegram-call module here
  (the heavy parts live in the child)."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import importlib.util
import logging
import sqlite3
import subprocess
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ahmad import brains, intents
from ahmad.assistant import MAIL_UNVERIFIED, YES_UNVERIFIED
from ahmad.core import callproto as cp
from ahmad.core import calltext, notify, ringer, studio
from ahmad.core.config import Settings
from ahmad.core.store import audit, is_halted
from ahmad.speakable import sentences
from ahmad.texting import FIXED

if TYPE_CHECKING:
    from ahmad.assistant import Assistant

log = logging.getLogger("ahmad.callctl")

SPEAK_WAIT_SECONDS = 20  # the most core waits for a closing line to be spoken before it hangs up anyway
STILL_SECONDS = 20  # how often a long task says that it is still going
# the modules of the `calls` extra. find_spec looks for them without importing any (they are heavy)
EXTRA_MODULES = ("pytgcalls", "ntgcalls", "faster_whisper", "kokoro_onnx", "numpy")
# the reasons that mean the owner's phone never rang and a plain ring would not work either
_NEVER_RANG = {
    "not_signed_in": "the ringer is not signed in",
    "not_configured": "the ringer is not set up",
    "ring_failed": "the call was refused",
}
_LIVE = frozenset(
    {"ringing", "incoming", "connected", "spoke", "heard", "silence"}
)  # events only a ringing phone gives


@dataclass
class Outcome:
    reason: str  # the code in "call ended" (callproto.CHILD_REASONS or CORE_REASONS, or max_time)
    seconds: int  # whole seconds from "connected" (0 when never connected)
    exchanges: int  # the owner's utterances that were heard
    connected: bool


class Child(Protocol):
    """What place() needs from a process. Tests give it a fake."""

    async def readline(self) -> bytes:  # b"" at the end
        ...

    def send(self, line: bytes) -> None: ...

    def kill(self) -> None: ...

    async def wait(self) -> int: ...


Spawn = Callable[[Settings], Awaitable[Child]]


# --- is two-way calling on, and can it work -----------------------------------------------------------------

_failure: str | None = None  # why the last prepare() failed: "models_missing" or "prepare_failed"

# Spec section 10, "Systematic failures". A call that ends before `connected` with one of these reasons counts
# as a failure. The reasons that already fall back to the plain ring (callproto.FALLBACK_REASONS) never count.
FAILURE_REASONS = frozenset({"ring_failed", "media_failed", "child_died"})
# How a call may end with nothing wrong: whoever asked for it is told about any other ending
ENDED_WELL = frozenset(
    {
        "owner_hung_up",
        "said_bye",
        "silence",
        "declined",
        "busy",
        "no_answer",
        "max_time",
        "hangup_by_core",
        "halted",
    }
)
WENT_WRONG = "Sorry, something went wrong on my side."
UNHEARD = "You didn't hear my last answer on the call. Press the key and ask me what it was."
FAILURE_LIMIT = 2  # counted failures with no connected call between them, after which two-way calling pauses
COOL_DOWN_SECONDS = 6 * 60 * 60  # the pause: from the last counted failure, then the next call is a probe
# Memory of this core process only: a restart forgets it, which is as good a moment as any to try again.
_streak = 0  # counted failures since a call last connected
_last_failure = 0.0  # _now() at the latest counted failure (read only while _streak is at the limit)


def _now() -> float:
    return time.monotonic()  # a name of its own so that a test can move the clock without moving asyncio's


def _record(out: Outcome) -> None:
    """Remember how a call ended. A connected call proves the whole path works and clears the count; any other
    ending that is not one of FAILURE_REASONS (a decline, a busy phone, no answer, a halt, a hard limit...)
    says nothing about the media path and leaves the count as it was."""
    global _streak, _last_failure
    if out.connected:
        _streak = 0
    elif out.reason in FAILURE_REASONS:
        _streak += 1
        _last_failure = _now()


def _models():
    """The speech-model module, imported when needed: only calls use it, and tests replace it."""
    from ahmad.core import callmodels

    return callmodels


def enabled(s: Settings) -> bool:
    return s.ahmad_calls and ringer.configured(s)


def unavailable_reason(s: Settings) -> str | None:
    """None when two-way calling can run; else "not_installed" (the `calls` extra), "prepare_failed",
    "models_missing", or "recent_failures" (FAILURE_LIMIT calls in a row failed, less than COOL_DOWN_SECONDS
    ago). Fixed codes only: never the text of an error. Reading it changes nothing, so ring_owner may ask
    twice. Once the cool-down has passed the count is still at the limit, so the next call is a probe: one
    more counted failure pauses calling again at once, and a connected call clears the count."""
    if any(importlib.util.find_spec(name) is None for name in EXTRA_MODULES):
        return "not_installed"
    if _failure:
        return _failure
    if not _models().ready(s):
        return "models_missing"
    if _streak >= FAILURE_LIMIT and _now() - _last_failure < COOL_DOWN_SECONDS:
        return "recent_failures"
    return None


def usable(s: Settings) -> bool:
    return enabled(s) and unavailable_reason(s) is None


def can_answer(s: Settings) -> bool:
    """Whether the owner can call Ahmad. The pause after failed calls is only for the calls Ahmad places."""
    return enabled(s) and unavailable_reason(s) in (None, "recent_failures")


async def prepare(s: Settings) -> None:
    """Copy and verify the speech models in a thread, and remember whether that worked. Never raises (it runs
    next to the other jobs of core), and never keeps the error: only a fixed code."""
    global _failure
    try:
        await asyncio.to_thread(_models().prepare, s)
        _failure = None
    except studio.Failed:
        _failure = "models_missing"
    except Exception:
        _failure = "prepare_failed"
    if _failure:
        log.warning("no two-way calls or voice notes: %s", _failure)


# --- the child process --------------------------------------------------------------------------------------


def child_env() -> dict[str, str]:
    """The same scrubbed environment Claude's child gets, plus two switches. No key is in it: the child finds
    the ringer settings in ahmad.env, which Settings() reads from the profile folder (spec section 8)."""
    return {**brains.scrubbed_env(), "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"}


class _Process:
    """A real child process as place() sees it."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc

    async def readline(self) -> bytes:
        return await self.proc.stdout.readline()

    def send(self, line: bytes) -> None:
        # the child may be gone already: readline() then ends, and that is how core learns of it
        with contextlib.suppress(OSError, RuntimeError):
            self.proc.stdin.write(line)

    def kill(self) -> None:
        with contextlib.suppress(OSError):  # ProcessLookupError is an OSError: it has gone already
            self.proc.kill()

    async def wait(self) -> int:
        return await self.proc.wait()


async def spawn(s: Settings, *args: str) -> Child:
    """Start the child (spec section 4.1), with `args` on its command line.
    Its standard error is thrown away: it could hold anything."""
    cwd = s.ahmad_work if s.ahmad_work.is_dir() else Path.home()
    proc = await asyncio.create_subprocess_exec(
        *_command(),
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=child_env(),
        cwd=cwd,
        creationflags=subprocess.CREATE_NO_WINDOW,  # core has no console; don't flash one up
    )
    return _Process(proc)


async def spawn_waiting(s: Settings) -> Child:
    """The child that waits for the owner's call (spec section 3.1)."""
    return await spawn(s, "--answer")


def _command() -> list[str]:
    import sys

    # -P: without it Python looks for modules in the working folder, which the owner can write to
    return [sys.executable, "-P", "-X", "utf8", "-m", "ahmad.core.callproc"]


# --- what is said -------------------------------------------------------------------------------------------

# the assistant's fixed lines that speak of a key press or a text, reworded for a call
_CALL_LINES = {**FIXED, MAIL_UNVERIFIED: "I only go into your email at the laptop, so I've left it alone."}
# a whole utterance that ends the call, as intents.normalise writes it
_BYE = frozenset(
    {
        "bye",
        "bye bye",
        "goodbye",
        "good bye",
        "ok bye",
        "okay bye",
        "thats all",
        "that is all",
        "nothing else",
        "hang up",
        "talk to you later",
    }
)

# Our own lines, and each sentence of them, as intents.normalise writes them. A transcript that equals one is
# the owner's phone playing Ahmad's voice back into the call. One-word lines stay out: "goodbye" is also what
# an owner says. The cost of a false match is one "Sorry, I didn't catch that".
_ECHOES = frozenset(
    n
    for words in calltext.LINES.values()
    for part in (words, *sentences(words))
    if len((n := intents.normalise(part)).split()) > 1
)


def pieces(text: str) -> list[str]:
    """`text` as the texts of "speak" commands: whole sentences, packed up to MAX_SPEAK_CHARS each (a longer
    sentence is cut hard). Control characters go, and so does anything with no letter or digit: the child
    drops a command it cannot say without a word, and core would wait for it."""
    clean = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    out: list[str] = []
    for sentence in sentences(clean):
        for i in range(0, len(sentence), cp.MAX_SPEAK_CHARS):
            part = sentence[i : i + cp.MAX_SPEAK_CHARS].strip()
            if not any(c.isalnum() for c in part):
                continue
            if out and len(out[-1]) + 1 + len(part) <= cp.MAX_SPEAK_CHARS:
                out[-1] += f" {part}"
            else:
                out.append(part)
    return out


def soft_limit() -> float:
    """Seconds after "connected" at which core starts to close. The child ends the call by itself at
    MAX_CALL_SECONDS, so core stops early enough for its closing lines to be heard."""
    return cp.MAX_CALL_SECONDS - SPEAK_WAIT_SECONDS


# --- one call -----------------------------------------------------------------------------------------------


class _End(Exception):
    """Control flow only: the call is over, and why. It holds nothing the owner said.
    how: "hangup" asks the child to leave, "gone" means it has left or is leaving by itself, "kill" kills it.
    `lines` are keys to say first (and to be heard through) before the hang-up."""

    def __init__(self, reason: str, *, how: str = "hangup", lines: tuple[str, ...] = ()):
        super().__init__(reason)
        self.reason, self.how, self.lines = reason, how, lines


class _Call:
    """One call, from starting the child until it is gone. Used once."""

    def __init__(
        self,
        s: Settings,
        conn: sqlite3.Connection,
        a: Assistant,
        approvals: list[int],
        urgent: bool,
        hold: Callable[[str], None],
        picked: Callable[[], None] | None = None,
        why: tuple[str, str] | None = None,
    ):
        self.s, self.conn, self.a = s, conn, a
        self.why = why  # a call set for a time: (what to say first, what to hold if that is not heard)
        self.picked = picked  # set: this waits for the owner's call, and tells the server when one comes
        self.limit: asyncio.Timeout | None = None
        self.approvals, self.urgent, self.hold = approvals, urgent, hold
        self.loop = asyncio.get_running_loop()
        self.child: Child | None = None
        self.rang = False  # an event proved the phone may have rung: from now on there is no plain ring
        self.placed = False  # the "call placed" row has been written
        self.exited = False  # the child said "ended" or closed its output: it is leaving by itself
        self.connected_at: float | None = None
        self.ended_at: float | None = None
        self.exchanges = 0
        self.mark = object()  # on this call's turns in the history, so that later ones can see them
        self.reason: str | None = None
        self.reading: asyncio.Future | None = None  # the one readline in flight: never dropped mid-call
        self.turn: asyncio.Task | None = None  # the turn whose answer has not been taken yet
        self.over = False  # nothing more is to be said
        self.asked: int | None = None  # the approval a yes or no now answers: the one just read out
        self.offer: str | None = None  # the kind he just offered to stop asking about
        self.reasked: set[int] = set()
        self.said = ""  # the last free text sent, normalised, to know its echo
        self.asks_back = False  # that text ended with a question of his own, as "Want more?"
        # one entry for each "speak" not yet heard through: what to hold if it never is
        self.unsaid: collections.deque[str | None] = collections.deque()

    def _texts(self) -> bool:
        """Whether the owner's phone may be texted what the call did not tell."""
        return self.a.phone_trusted() and notify.configured(self.s)

    def _audit(self, decision: str, **detail) -> None:
        audit(self.conn, "core", "message.owner", decision, 1, **detail)

    def _send(self, msg: dict) -> None:
        self.child.send(cp.encode(msg))

    def _note(self, event: dict) -> None:
        """Every event the child sends goes through here, even one core is no longer interested in, so that a
        ring is never missed: section 10 allows the plain ring only when no `ringing` event came."""
        if event["event"] in _LIVE:
            self.rang = True
        if event["event"] == "spoke" and event["key"] == cp.SPEECH_KEY and self.unsaid:
            self.unsaid.popleft()
        if event["event"] == "ringing" and not self.placed:
            self.placed = True
            self._audit("call placed", approvals=self.approvals)
        if event["event"] == "incoming":
            self._audit("call received")

    # -- reading the child --

    async def _line(self, until: float | None, also: asyncio.Task | None = None) -> bytes | None:
        """The child's next line, or None when `until` passes or `also` finishes first. The read then stays
        in flight for the next time, so no line is lost."""
        if self.reading is None:
            self.reading = asyncio.ensure_future(self.child.readline())
        await asyncio.wait(
            {self.reading, also} if also else {self.reading},
            timeout=None if until is None else max(0.0, until - self.loop.time()),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not self.reading.done():
            return None
        reading, self.reading = self.reading, None
        return reading.result()

    async def _next(self, until: float | None = None, also: asyncio.Task | None = None) -> dict | None:
        """The next event, or None as for _line. A line that is no valid event, the end of the child's output
        and an "ended" event each end the call. A line is never quoted."""
        try:
            line = await self._line(until, also)
        except ValueError:  # a line longer than the pipe reader takes
            raise _End("protocol_error") from None
        except OSError:
            line = b""
        if line is None:
            return None
        if not line:
            self.exited = True
            raise _End("child_died" if self.rang else "child_died_early", how="gone")
        try:
            event = cp.decode_event(line)
        except cp.ProtocolError:
            raise _End("protocol_error") from None
        if event["event"] == "ended":
            self.exited = True
            raise _End(event["reason"], how="gone")
        self._note(event)
        return event

    async def _drain(self, stop: Callable[[dict], bool], seconds: float) -> bool:
        """Read and drop events until stop(event) is true (True), or the child has ended, or the time is up
        (False). Used while core is closing the call: nothing the child says then changes anything."""
        until = self.loop.time() + seconds
        while True:
            try:
                line = await self._line(until)
            except (ValueError, OSError):  # a line too long for the pipe, or a broken pipe: stop listening
                return False
            if line is None:
                return False
            if not line:
                self.exited = True
                return False
            try:
                event = cp.decode_event(line)
            except cp.ProtocolError:
                continue  # dropped: the call is already ending
            if event["event"] == "ended":
                self.exited = True
                return False
            self._note(event)
            if stop(event):
                return True

    # -- the call itself --

    def _say(self, key: str, listen: bool = True) -> None:
        self.said = ""  # an echo is of the last thing said: words dropped as one get through when repeated
        self._send({"say": key, "listen": listen})

    def _speak(self, answer: str, keep: str | None = None, question: str = "") -> None:
        """Say free text and then listen. `keep` is held if the answer is not heard through; a question asked
        again needs no holding, as the approval stays waiting."""
        parts = pieces(answer)
        marks: list[str | None] = [None] * len(parts)
        if parts:
            marks[-1] = keep
        more = pieces(question)
        parts += more
        marks += [None] * len(more)
        if not parts:
            self._say("didnt_catch")
            return
        self.said = intents.normalise(" ".join(parts))
        self.asks_back = parts[-1].rstrip().endswith("?")
        for i, (part, mark) in enumerate(zip(parts, marks, strict=True), 1):
            self.unsaid.append(mark)
            self._send({"speak": part, "listen": i == len(parts)})

    def _first(self, ids: Collection[int]) -> int | None:
        """Which of these approvals to ask about: the oldest that still waits, and one about email last."""
        return next((i for i in self.a.waiting(call=True) if i in ids), None)

    def _open(self) -> None:
        """Read out the first of this ring's approvals that still waits."""
        self.asked = self._first(self.approvals)
        if self.asked is None:
            self._say("sorted")
        else:
            self._speak(self.a.gate.ask(self.asked, call=True))

    def _yes_echo(self, text: str) -> bool:
        """A yes that the question itself contains ("tell Ali okay"). Only the question counts, not the answer
        said before it: "Okay, I won't. Next one." must not make the owner's own "okay" unusable."""
        if self.asked is None or intents.match_reply(text) != "yes":
            return False
        question = intents.normalise(self.a.gate.ask(self.asked, call=True))
        return f" {intents.normalise(text)} " in f" {question} "

    def _heard(self, text: str) -> None:
        """One utterance: answered at once with a fixed line, or a turn is started for it."""
        n = intents.normalise(text)
        # a short "no" is never an echo: every question says "leave it", and refusing is the safe direction
        if not n:  # nothing, or only punctuation: a phantom
            self._say("didnt_catch")
        elif intents.is_kill(text):  # there is no stop word on a call
            self._say("no_stop")
        elif n in _ECHOES or (len(n.split()) >= 4 and f" {n} " in f" {self.said} ") or self._yes_echo(text):
            self._say("didnt_catch")
        elif n in _BYE:
            raise _End("said_bye", lines=("goodbye",))
        elif (
            self.asked is None
            and self.offer is None
            and intents.match_reply(text)
            and (still := self._first(self.reasked))
            and not (self.asks_back and intents.match_reply(text) == "yes")  # that yes is for "Want more?"
        ):
            # misheard twice, then a clear yes or no: put the question again, or "cancel that" would undo
            # something else
            self.asked = still
            self._speak(self.a.gate.ask(self.asked, call=True))
        else:
            self.turn = asyncio.ensure_future(self._turn(text))
            self.a.track(self.turn)  # a halt cancels it; the set also keeps it alive after the call

    def _send_piece(self, piece: str) -> None:
        """Not awaited: the call goes on, and the file goes out after it too. A halt cancels it."""

        def done(t: asyncio.Task) -> None:
            if t.cancelled() or t.exception() or not t.result():
                self.hold(notify.PhoneOnly(piece))

        task = asyncio.create_task(self.a.text_piece(piece))
        self.a.track(task)
        task.add_done_callback(done)

    async def _turn(self, text: str) -> tuple[str, str | None, str]:
        """Give one utterance to the assistant: (the answer, what to hold if it is not heard, a question to
        put again)."""
        asked, trace, lines = self.asked, {"call": self.mark}, []
        offer, self.offer = self.offer, None
        # no await between this and hear() reading it, so a yes can only land on the question just read out
        self.a.open = ("approval", asked) if asked is not None else ("offer", offer) if offer else None
        try:
            async for line in self.a.hear(text, verified=False, trace=trace, call=True):
                if line:
                    lines.append(line)
        except Exception as e:  # one bad turn must not end the call. Never repr(e): it may hold text
            audit(self.a.conn, "core", "core.error", "failed", error=type(e).__name__)
            # not "didn't catch that": a yes may have been used up, so it must not be said again for nothing
            return WENT_WRONG, f"Answer to your call: {WENT_WRONG}", ""
        finally:  # a question put on a call is not left open for a yes at the laptop to land on
            ours = [("approval", i) for i in (asked, trace.get("asked")) if i is not None]
            ours += [("offer", kind) for kind in (offer, trace.get("offer")) if kind]
            if self.a.open in ours:
                self.a.open = None
        self.offer = trace.get("offer")
        new = self.asked = trace.get("asked")
        if YES_UNVERIFIED in lines:  # the question stays open: a no still answers it
            self.asked = asked
        question = ""
        if (
            asked is not None
            and new is None
            and intents.match_reply(text) is None  # they spoke of something else
            and asked not in self.reasked
            and asked in self.a.gate.waiting()
        ):
            self.reasked.add(asked)
            self.asked = asked
            question = self.a.gate.ask(asked, call=True)
        elif asked is None and new is None and intents.match_reply(text):  # a yes to "Want more?", or was it?
            if still := self._first(self.reasked):
                self.asked = still
                question = self.a.gate.ask(self.asked, call=True)
        if piece := trace.get("piece"):  # something he wrote for Laree, or an agent did
            if len(piece) > notify.MAX_TEXT:
                self._send_piece(piece)
            else:
                self.hold(notify.PhoneOnly(piece))
        reworded = {} if self.a.phone_trusted() else _CALL_LINES
        answer = "\n".join(reworded.get(line, line) for line in lines)
        ask = "" if new is None else self.a.gate.ask(new, call=True)
        if self.offer:
            ask = self.a.put(("offer", self.offer))
        # held if it is not heard through: without the question, which stays waiting anyway
        body = answer.removesuffix(ask).strip().removesuffix("Next one.").strip()
        keep = f"Answer to your call: {body}" if body else None
        if keep and self._texts():
            keep = notify.PhoneOnly(keep)
        elif keep and trace.get("owner_only"):  # the laptop says it to whoever is there
            keep = UNHEARD
        return answer, keep, question

    async def _talk(self, spawn_child: Spawn) -> None:
        """From the start of the child to the end of the dialogue. Only ever leaves by raising _End."""
        try:
            self.child = await spawn_child(self.s)
        except Exception:  # an OSError mostly: a program that cannot start. Never its text
            raise _End("child_start_failed", how="gone") from None
        ready = await self._next(self.loop.time() + cp.READY_SECONDS)
        if ready is None:
            raise _End("ready_timeout", how="kill")
        if ready["event"] != "ready":
            raise _End("protocol_error")
        # with no limit on time when it waits for the owner's call
        if (await self._next())["event"] != ("incoming" if self.picked else "ringing"):
            raise _End("protocol_error")
        if self.picked:
            self.limit.reschedule(self.loop.time() + cp.HARD_LIMIT_SECONDS)
            if is_halted(self.conn):
                raise _End("halted")
            self.picked()
        # the child has its own, shorter limits: this one is for a child that is stuck
        up = await self._next(self.loop.time() + cp.READY_SECONDS + 2 * cp.RING_SECONDS)
        if up is None:
            raise _End("ready_timeout", how="kill")
        if up["event"] != "connected":
            raise _End("protocol_error")
        self.connected_at = self.loop.time()
        self._audit("call answered")
        max_at = self.connected_at + soft_limit()
        if self.why:
            said, unheard = self.why
            self.why = None
            self._speak(said, keep=unheard)
            # so that "what was that about?" can be answered
            self.a._remember(self.a.epoch, "(You rang me at the time I set.)", said, True, self.mark)
        elif self.picked or not self.approvals:  # the owner called, or asked to be called
            self._say("hello")
        else:
            self._say(calltext.opening_key(self.urgent), listen=False)
            self._open()
        still_at = 0.0
        while True:
            if self.loop.time() >= max_at:
                later = "text_later" if self._texts() else "result_later"
                last = (later, "goodbye") if self.turn else ("goodbye",)
                raise _End("max_time", lines=last)
            if self.turn and self.turn.done():
                answer, keep, question = self.turn.result()
                self.turn = None
                self._speak(answer, keep, question)
            if self.turn and self.loop.time() >= still_at:
                self._say("still_on_it", listen=False)
                still_at += STILL_SECONDS
            event = await self._next(min(max_at, still_at) if self.turn else max_at, self.turn)
            if event is None or event["event"] == "spoke":
                continue
            # "refused" too (core only sends keys of calltext.LINES), and nothing is heard during a turn
            if self.turn or event["event"] not in ("heard", "silence"):
                raise _End("protocol_error")
            if event["event"] == "silence":
                raise _End("silence", lines=("goodbye",))
            self.exchanges += 1
            self._heard(event["text"])
            del event  # the transcript is not kept past its turn
            still_at = self.loop.time() + STILL_SECONDS

    async def _close(self, end: _End) -> None:
        """Say the closing lines (and wait until the child has spoken each, or it would cut them off), then
        hang up and wait for the child to say so."""
        if end.how != "hangup" or self.child is None:
            return
        # while a long text still plays, a closing line would only wait behind it: hang up now
        for key in () if self.unsaid else end.lines:
            self._say(key, listen=False)
            if not await self._drain(
                lambda ev, key=key: ev["event"] == "spoke" and ev["key"] == key, SPEAK_WAIT_SECONDS
            ):
                break  # it ended, or took too long: hang up now
        self._send({"hangup": True})
        await self._drain(lambda _ev: False, cp.EXIT_GRACE_SECONDS)

    async def _reap(self) -> None:
        """Leave no child behind: ringer.lock is only let go once it is gone. A child that ended by itself
        gets EXIT_GRACE_SECONDS to exit; any other is killed at once. A second halt cannot skip the wait."""
        if self.reading and not self.reading.cancel() and not self.reading.cancelled():
            self.reading.exception()  # it had finished already: take its error, if any
        if self.child is None:
            return
        if not self.exited:
            self.child.kill()
        waiter = asyncio.ensure_future(self.child.wait())
        try:
            done, _ = await asyncio.wait({waiter}, timeout=cp.EXIT_GRACE_SECONDS)
            if not done:
                self.child.kill()
                await asyncio.wait({waiter}, timeout=cp.EXIT_GRACE_SECONDS)  # a kill is quick
        except asyncio.CancelledError:  # halted again: the child still dies first
            self.child.kill()
            await asyncio.wait({waiter}, timeout=cp.EXIT_GRACE_SECONDS)
            raise

    def _seconds(self) -> int:
        if self.connected_at is None:
            return 0
        return max(
            0, int((self.ended_at if self.ended_at is not None else self.loop.time()) - self.connected_at)
        )

    def _keep_turn(self, turn: asyncio.Task) -> None:
        """A turn that outlived the call, or finished just as it ended. A halted one has nothing to hold."""
        if not turn.cancelled() and not turn.exception() and (keep := turn.result()[1]):
            self.hold(keep)

    def _keep_rest(self) -> None:
        """Hold what the owner did not get to hear."""
        if self.why:  # never picked up
            self.hold(self.why[1])
        if self.turn:
            self.turn.add_done_callback(self._keep_turn)
        for keep in filter(None, self.unsaid):
            self.hold(keep)

    async def run(self, spawn_child: Spawn) -> Outcome:
        """The whole call. Leaves one "call ended" row (none when the owner never called) and no child,
        whatever happens, a halt included."""
        try:
            async with asyncio.timeout(None if self.picked else cp.HARD_LIMIT_SECONDS) as self.limit:
                end = _End("internal_error")
                try:
                    await self._talk(spawn_child)
                except _End as e:
                    end = e
                except Exception:  # a fault of ours: the owner is not left on the line, and nothing is quoted
                    end = _End("internal_error")
                self.reason = end.reason
                self.over = True
                with contextlib.suppress(Exception):  # the child is killed below if it is still there
                    await self._close(end)
                self.ended_at = self.loop.time()
        except TimeoutError:  # only the limit above ends up here: everything inside it is caught
            self.reason = self.reason or "hard_limit"
        except asyncio.CancelledError:  # a halt from outside the call
            self.reason = "halted"
            raise
        finally:
            self.over = True
            if self.ended_at is None:
                self.ended_at = self.loop.time()
            try:
                if self.rang or not self.picked:
                    self._audit(
                        "call ended",
                        reason=self.reason or "internal_error",
                        seconds=self._seconds(),
                        exchanges=self.exchanges,
                    )
            finally:  # even when the row cannot be written (a full disk)
                try:
                    await self._reap()
                finally:
                    self._keep_rest()
        return Outcome(self.reason, self._seconds(), self.exchanges, self.connected_at is not None)


async def place(
    s: Settings,
    conn: sqlite3.Connection,
    a: Assistant,
    *,
    approvals: list[int],
    urgent: bool,
    hold: Callable[[str], None],
    spawn: Spawn = spawn,
    why: tuple[str, str] | None = None,
) -> Outcome:
    """Call the owner for these approvals, two-way, or with none because the owner asked for a call: that
    one never falls back to a plain ring, which would say nothing. Holds ringer.lock until the child has
    gone (so the ringer session has one holder), audits spec section 9, and rings the plain way once, inside
    the same lock, only when the rule of section 10 allows. Raises ringer.RingFailed only when the owner's
    phone never rang; returns the Outcome otherwise. A halt cancels it: the child is killed and "call ended"
    says "halted". Every call that returns or raises RingFailed is counted by _record (spec section 10); a
    halt is not."""
    if not ringer.configured(s):  # before the lock, as ring() does: a call that cannot work never waits
        raise ringer.RingFailed("the ringer is not set up")
    async with ringer.lock:
        call = _Call(s, conn, a, approvals, urgent, hold, why=why)
        out = await call.run(spawn)
        _record(out)  # before any branch below: a ring_failed call raises RingFailed from here on
        # the phone was asked to ring: that was this slot's ring, whatever came after. Only a request that
        # Telegram refused never rang
        if call.rang and out.reason != "ring_failed":
            return out
        if (
            approvals and out.reason in cp.FALLBACK_REASONS
        ):  # section 10, and the child is gone: once, inside the lock
            await ringer.ring_locked(s)
            return out
        raise ringer.RingFailed(_NEVER_RANG.get(out.reason, "the call did not start"))


async def answer(
    s: Settings,
    conn: sqlite3.Connection,
    a: Assistant,
    *,
    hold: Callable[[str], None],
    picked: Callable[[], None],
    spawn: Spawn = spawn_waiting,
) -> Outcome:
    """Wait until the owner calls Ahmad, pick up and talk (spec section 3.1). `picked` is called when the call
    comes in. Holds ringer.lock all the while, so whoever wants to ring the owner must cancel this first: the
    child is gone when the cancelled task ends. Whatever goes wrong, nothing rings the owner back."""
    async with ringer.lock:
        out = await _Call(s, conn, a, [], False, hold, picked).run(spawn)
        if (
            out.connected
        ):  # it proves that calls work; a failure here says nothing about the calls Ahmad places
            _record(out)
        return out
