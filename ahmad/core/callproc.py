"""The two-way call child: `python -m ahmad.core.callproc` (spec/SPEC-calls.md, sections 3 to 5, 8 and 10).
With `--answer` it places no call: it waits, for days if need be, until the owner calls Ahmad, and picks up
(section 3.1). The speech models load only then, while the owner hears it ring.

Core starts one child for each call. Core and child talk by JSON lines: commands on standard input, events on
the real standard output (ahmad.core.callproto). The child places the call, says the fixed lines of
ahmad.core.calltext (looked up by key) and the free text of "speak" commands, listens for one utterance at a
time, and reports what it heard. It never opens the database, never writes a file and never logs: the
transcript leaves the child in one place only, the `text` of a `heard` event. Free text to be said stays in
memory: no log, exception, event or file ever holds it.

Importing this module is cheap and works without the `calls` extra. The speech models (ahmad.core.callaudio)
are imported inside the thread that loads them, and telethon and pytgcalls only inside `open_phone`, which
is the only code that touches them. Only a fixed reason code ever leaves the child about a failure, never an
exception message: those can hold server text or the owner's access hash.

Time limits kept here, each on its own clock: the call (MAX_CALL_SECONDS after `connected`), the child's whole
life (HARD_LIMIT_SECONDS, also by a timer thread that works when the event loop is wedged; with --answer it
counts from the moment the owner calls), the owner's
silence and the longest utterance (passed to the voice), and the wait for an answer (RING_SECONDS). A lost
connection after connect gives no hang-up update (read in the source, unverified), so these limits are what
end such a call."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, Protocol

from ahmad.core import callproto, calltext
from ahmad.core.config import Settings
from ahmad.speakable import chunks as speech_chunks

TICK = 0.1  # how often the watchdog looks at the clocks and at the phone
CLEANUP_SECONDS = 4  # the most that hanging up, or disconnecting, may take (each)
DIAL_SLACK_SECONDS = 30  # on top of RING_SECONDS: key exchange and media connection after the answer
TRANSCRIBE_SLACK_SECONDS = 10  # on top of the listening limits: speech to text on the last utterance
CHUNK_SECONDS = 0.01  # outgoing audio goes out in chunks of 10 ms ...
CHUNK_BYTES = 480  # ... which is 240 samples of 16 bit mono at 24 kHz; whether ntgcalls wants whole
# chunks of this size is unverified (spec/SPEC-calls-api-notes.md, section 5)
HEAD_START_SECONDS = 0.2  # the sender may be this far ahead of real time, never more
HEARD_BACKLOG = 3000  # incoming frames kept while nobody listens (a minute or so); the oldest are dropped
# rendered before the phone rings: core says one of them first
OPENING_KEYS = ("alert_urgent", "alert_calm", "hello")
ANSWER_KEYS = ("hello",)  # the same for a call from the owner

# What the child may send before "ringing" (spec section 4.2). Anything else is turned into internal_error.
_BEFORE_RINGING = frozenset(
    {"not_signed_in", "not_configured", "models_missing", "audio_failed", "internal_error"}
)


class CallFailed(Exception):
    """The call cannot go on. `reason` is a fixed code from callproto.CHILD_REASONS; the cause is dropped."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Phone(Protocol):
    """The only thing that talks to Telegram and ntgcalls. TelegramPhone is the real one."""

    heard: asyncio.Queue[bytes]  # incoming 16 kHz s16le mono, filled by the frame handler
    hung_up: asyncio.Event  # set by the hang-up handler or a lost connection

    async def incoming(self) -> None:
        """Wait until the owner calls. Raises CallFailed when the connection is lost."""

    async def dial(self) -> None:
        """Place the call, or pick up the one that came in, and return when media is connected. Raises
        CallFailed."""

    async def send(self, pcm: bytes) -> None:
        """One 10 ms chunk of 24 kHz s16le mono."""

    async def hang_up(self) -> None: ...

    async def close(self) -> None: ...


class FakePhone:
    """A phone that talks to nobody, for tests (and for an in-process child). `fail` is the reason code that
    dial() raises. The owner is played by the test: owner_says() puts audio in `heard`, owner_hangs_up() sets
    `hung_up`."""

    def __init__(self, fail: str | None = None) -> None:
        self.heard: asyncio.Queue[bytes] = asyncio.Queue()
        self.hung_up = asyncio.Event()
        self.fail = fail
        self.sent: list[bytes] = []
        self.calls: list[str] = []  # "dial", "hang_up" and "close", in the order they happened
        self.asked = asyncio.Event()

    async def incoming(self) -> None:
        await self.asked.wait()

    async def dial(self) -> None:
        self.calls.append("dial")
        if self.fail:
            raise CallFailed(self.fail)

    async def send(self, pcm: bytes) -> None:
        self.sent.append(pcm)

    async def hang_up(self) -> None:
        self.calls.append("hang_up")

    async def close(self) -> None:
        self.calls.append("close")

    def owner_says(self, pcm: bytes) -> None:
        self.heard.put_nowait(pcm)

    def owner_calls(self) -> None:
        self.asked.set()

    def owner_hangs_up(self) -> None:
        self.hung_up.set()


def _quiet_loggers() -> None:
    """Both libraries log the owner's access hash and every update; their loggers are silenced."""
    for name in ("pytgcalls", "telethon"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


async def _quiet(coro: Any) -> None:
    """A cleanup step that may fail (the owner may have hung up) without hiding the real outcome."""
    with contextlib.suppress(Exception):
        await asyncio.wait_for(coro, CLEANUP_SECONDS)


class TelegramPhone:
    """The real phone, over Telethon and pytgcalls. Built by open_phone, which hands over the imported names
    in `lib`, so this class itself imports nothing. Written from spec/SPEC-calls-api-notes.md; it has never
    run against Telegram. What that file lists as unverified is unverified here too: that the owner's app
    accepts the call, that ntgcalls honours 24 kHz out and 16 kHz in, that record() works right after play(),
    what size and rate the incoming frames have, and that a hang-up produces DISCARDED_CALL."""

    def __init__(self, client: Any, calls: Any, owner_id: int, lib: Any) -> None:
        self.heard: asyncio.Queue[bytes] = asyncio.Queue()
        self.hung_up = asyncio.Event()
        self._client, self._calls, self._owner, self._lib = client, calls, owner_id, lib

        # Exactly two handlers, and each only puts something on a queue or sets an event (they run together
        # in one gather, so they must not work). With updates on, the ringer account receives whatever
        # Telegram sends it, and everything else is ignored. Only incoming() adds more.
        # filtered by direction only, not by device: which device incoming frames report is unverified
        @calls.on_update(lib.filters.stream_frame(lib.Direction.INCOMING))
        async def _frames(_: Any, update: Any) -> None:
            if update.chat_id != owner_id:
                return
            for frame in update.frames:
                if self.heard.qsize() >= HEARD_BACKLOG:
                    self.heard.get_nowait()
                self.heard.put_nowait(frame.frame)

        @calls.on_update(lib.filters.chat_update(lib.ChatUpdate.Status.DISCARDED_CALL))
        async def _discarded(_: Any, update: Any) -> None:
            # the attribute name `chat_id` of ChatUpdate is not verified: without it every discard counts
            if getattr(update, "chat_id", owner_id) == owner_id:
                self.hung_up.set()

    async def incoming(self) -> None:
        """Wait for a call from the owner. A call from anybody else is left ringing and never picked up."""
        lib, owner_id, asked = self._lib, self._owner, asyncio.Event()

        async def never(*_: Any, **__: Any) -> None:
            raise RuntimeError("this child only picks up")

        # play() picks up a call that is waiting, but when the owner has hung up a moment before, it would
        # call them instead (seen offline with the real library): this process must never place a call
        if not hasattr(self._calls._app, "request_call"):
            raise CallFailed("internal_error")
        self._calls._app.request_call = never

        # pytgcalls' own update, not Telegram's: it comes when play() can pick up
        @self._calls.on_update(lib.filters.chat_update(lib.ChatUpdate.Status.INCOMING_CALL))
        async def _incoming(_: Any, update: Any) -> None:
            if update.chat_id == owner_id:
                asked.set()

        async def _received(update: Any) -> None:
            """Tell Telegram that the call has reached us. pytgcalls never does, and without it the owner's
            app may give up while the speech models load (unverified)."""
            call = update.phone_call
            if isinstance(call, lib.PhoneCallRequested) and call.admin_id == owner_id:
                await _quiet(
                    self._client(lib.ReceivedCallRequest(lib.InputPhoneCall(call.id, call.access_hash)))
                )

        self._client.add_event_handler(_received, lib.Raw(lib.UpdatePhoneCall))
        ring = asyncio.ensure_future(asked.wait())
        try:
            await asyncio.wait({ring, self._client.disconnected}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ring.cancel()
        if not asked.is_set():
            raise CallFailed("internal_error")  # the connection is lost for good: core starts a new child

    async def dial(self) -> None:
        lib = self._lib
        stream = lib.MediaStream(
            lib.ExternalMedia.AUDIO, lib.AudioParameters(24000, 1), video_flags=lib.MediaStream.Flags.IGNORE
        )
        try:
            # play() returns only when media is connected (or raises one of the errors below)
            await self._calls.play(self._owner, stream, lib.CallConfig(timeout=callproto.RING_SECONDS))
        except lib.CallBusy:  # before CallDeclined: a busy discard also carries the plain discarded flag
            raise CallFailed("busy") from None
        except lib.CallDeclined:
            raise CallFailed("declined") from None
        except lib.TimedOutAnswer:
            raise CallFailed("no_answer") from None
        except lib.TelegramServerError:
            raise CallFailed("media_failed") from None
        except Exception:  # never str(e): it may hold server text or the access hash
            raise CallFailed("ring_failed") from None
        try:
            # incoming audio is a separate step (16 kHz mono is what Whisper and Silero use)
            record = lib.RecordStream(audio=True, audio_parameters=lib.AudioParameters(16000, 1))
            await self._calls.record(self._owner, record)
        except Exception:
            raise CallFailed("media_failed") from None

    async def send(self, pcm: bytes) -> None:
        try:
            await self._calls.send_frame(self._owner, self._lib.Device.MICROPHONE, pcm)
        except Exception:
            raise CallFailed("media_failed") from None

    async def hang_up(self) -> None:
        with contextlib.suppress(Exception):  # NotInCallError when the owner hung up first
            await self._calls.leave_call(self._owner)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._client.disconnect()


async def open_phone(s: Settings) -> Phone:
    """Connect Telegram, check the ringer is signed in, seed the owner into the session and start PyTgCalls.
    Raises CallFailed with a fixed code before anything has been asked to ring. Never prompts: the child's
    standard input is the protocol, so this connects and checks authorisation itself, and pytgcalls then finds
    a connected client and never calls Telethon's start()."""
    _quiet_loggers()
    try:  # the only imports of telethon and pytgcalls (ahmad.core.ringer imports telethon itself)
        from ntgcalls import TelegramServerError
        from pytgcalls import PyTgCalls, filters
        from pytgcalls.exceptions import CallBusy, CallDeclined, TimedOutAnswer
        from pytgcalls.pytgcalls_session import PyTgCallsSession
        from pytgcalls.types import (
            CallConfig,
            ChatUpdate,
            Device,
            Direction,
            ExternalMedia,
            MediaStream,
            RecordStream,
        )
        from pytgcalls.types.raw import AudioParameters
        from telethon.events import Raw
        from telethon.tl import types as tl
        from telethon.tl.functions.phone import ReceivedCallRequest

        from ahmad.core import ringer
    except ImportError:
        raise CallFailed("internal_error") from None
    if not ringer.configured(s):
        raise CallFailed("not_configured")
    lib = SimpleNamespace(
        filters=filters,
        Direction=Direction,
        ChatUpdate=ChatUpdate,
        Device=Device,
        ExternalMedia=ExternalMedia,
        MediaStream=MediaStream,
        RecordStream=RecordStream,
        CallConfig=CallConfig,
        AudioParameters=AudioParameters,
        CallBusy=CallBusy,
        CallDeclined=CallDeclined,
        TimedOutAnswer=TimedOutAnswer,
        TelegramServerError=TelegramServerError,
        Raw=Raw,
        UpdatePhoneCall=tl.UpdatePhoneCall,
        PhoneCallRequested=tl.PhoneCallRequested,
        InputPhoneCall=tl.InputPhoneCall,
        ReceivedCallRequest=ReceivedCallRequest,
    )
    client = None
    opened = False
    try:
        owner_id, access = ringer.owner(s)
        client = ringer.client(s, listen=True)  # updates on: without them play() could only time out
        await client.connect()
        if not await client.is_user_authorized():
            raise CallFailed("not_signed_in")
        # a string session knows nobody: without this play() fails for an owner who is not a contact
        # (a list: with a single User object Telethon stores nothing)
        client.session.process_entities([tl.User(id=owner_id, access_hash=access)])
        PyTgCallsSession.notice_displayed = True  # skips a banner on stdout and a request to GitHub
        calls = PyTgCalls(client)  # inside the running loop: it reads the current one
        phone = TelegramPhone(client, calls, owner_id, lib)
        await calls.start()
        opened = True
        return phone
    except CallFailed:
        raise
    except Exception:
        raise CallFailed("internal_error") from None
    finally:
        if client is not None and not opened:
            await _quiet(client.disconnect())


def _prepare_voice(s: Settings, voice: Any, keys: tuple[str, ...] = OPENING_KEYS) -> Any:
    """Load the speech models (when `voice` is None) and render the opening lines, so the first words are
    ready the moment the owner answers. Runs in a thread. Raises CallFailed with a fixed code, never the
    cause."""
    if voice is None:
        try:
            from ahmad.core import callaudio  # imports numpy, faster-whisper and kokoro: only here

            voice = callaudio.Voice(s.models_dir, s.ahmad_call_voice)
        except ImportError:  # the calls extra is not installed
            raise CallFailed("internal_error") from None
        except Exception:  # a file that is missing or will not load
            raise CallFailed("models_missing") from None
    try:
        for key in keys:
            voice.render(key)
    except Exception:
        raise CallFailed("audio_failed") from None
    return voice


def _chunks(pcm: bytes) -> Iterator[bytes]:
    """10 ms pieces. The tail is padded with silence to a whole piece: whether send_frame needs whole pieces
    is unverified, and a padded one is safe either way."""
    pcm += b"\0" * (-len(pcm) % CHUNK_BYTES)
    for i in range(0, len(pcm), CHUNK_BYTES):
        yield pcm[i : i + CHUNK_BYTES]


def _drain(queue: asyncio.Queue[bytes]) -> None:
    while not queue.empty():
        queue.get_nowait()


def _forget_error(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()  # fetched, so nothing is logged about a task that nobody waits for any more


def _outcome(task: asyncio.Future) -> str:
    if task.cancelled():
        return "internal_error"
    error = task.exception()
    if error is None:
        return task.result()
    return error.reason if isinstance(error, CallFailed) else "internal_error"


class _Call:
    """One call, from start to `ended`. Three tasks run side by side: the reader of commands, the watchdog,
    and the call itself. Whichever of the watchdog and the call finishes first decides the reason."""

    def __init__(
        self,
        s: Settings,
        commands: asyncio.Queue[bytes | None],
        emit: Callable[[dict], None],
        open_phone: Callable[[Settings], Any],
        voice: Any,
        clock: Callable[[], float],
        answer: bool,
    ) -> None:
        self.s, self.commands, self.emit, self.open_phone, self.voice, self.clock = (
            s,
            commands,
            emit,
            open_phone,
            voice,
            clock,
        )
        self.answer = answer  # wait for the owner's call instead of placing one
        self.phone: Phone | None = None
        self.ringing = False  # "ringing" or "incoming" has been sent: there is a call to hang up
        self.born: float | None = None  # when the time limits started: waiting for a call has none
        self.connected_at: float | None = None
        self.inbox: asyncio.Queue[dict] = asyncio.Queue()  # decoded commands, in the order they came
        self.eof = False  # standard input is closed: core is gone
        self.hangup_asked = False
        self.lines = 0  # fixed lines ("say") still waiting in the inbox: a hang-up lets them be heard
        self.breakable = False  # a long text or the listening is on: a hang-up need not wait for it
        self._job: asyncio.Future | None = None

    async def run(self) -> str:
        if not self.answer:
            self.born = self.clock()
        reader = asyncio.ensure_future(self._read())
        main = asyncio.ensure_future(self._main())
        dog = asyncio.ensure_future(self._watch())
        reason = "internal_error"
        try:
            await asyncio.wait({main, dog}, return_when=asyncio.FIRST_COMPLETED)
            reason = _outcome(main if main.done() else dog)
        finally:
            for task in (reader, main, dog):
                task.cancel()
            await asyncio.gather(reader, main, dog, return_exceptions=True)
            if self._job is not None:
                self._job.cancel()
            if self.phone is not None:
                if self.ringing:
                    await _quiet(self.phone.hang_up())
                await _quiet(self.phone.close())
            reason = self._legal(reason)
            seconds = 0 if self.connected_at is None else max(0.0, round(self.clock() - self.connected_at, 1))
            self.emit({"event": "ended", "reason": reason, "seconds": seconds})
        return reason

    def _legal(self, reason: str) -> str:
        """Before "ringing" the child may only send the codes of _BEFORE_RINGING (core decides about the
        fallback ring from that), so a hard limit, a hang-up or a stray code there is an internal error."""
        if reason not in callproto.CHILD_REASONS:
            return "internal_error"
        if not self.ringing and reason not in _BEFORE_RINGING:
            return "internal_error"
        return reason

    async def _read(self) -> None:
        while (line := await self.commands.get()) is not None:
            try:
                command = callproto.decode_command(line)
            except callproto.ProtocolError:
                # shortcut: a line that is not a command has no event to answer it (the only one that
                # exists is `refused` for a say), so it is dropped without a word, an action or a copy
                continue
            if "hangup" in command:
                self.hangup_asked = True
            self.lines += "say" in command
            self.inbox.put_nowait(command)
        self.eof = True

    async def _watch(self) -> str:
        # Left a margin of EXIT_GRACE_SECONDS for the hang-up, the disconnect and the last event: the child's
        # whole life is HARD_LIMIT_SECONDS. (main() has a timer thread for the case that this loop is wedged.)
        life = callproto.HARD_LIMIT_SECONDS - callproto.EXIT_GRACE_SECONDS
        while True:
            now = self.clock()
            if self.born is not None and now >= self.born + life:
                return "max_time"
            # End of input is core gone: at once. A hang-up command is an ordered one once the call is up
            # (core sends "goodbye" and then "hangup", and the goodbye must be heard), before it, at once.
            if self.eof or (self.hangup_asked and self.connected_at is None):
                return "hangup_by_core"
            if self.breakable and self.hangup_asked and not self.lines:  # no goodbye to say before it
                return "hangup_by_core"
            if self.connected_at is not None:
                if now >= self.connected_at + callproto.MAX_CALL_SECONDS:
                    return "max_time"
            # before connect dial() reports how our own call ended, but it never learns that a caller gave up
            if self.connected_at is not None or (self.answer and self.ringing):
                if self.phone.hung_up.is_set():
                    return "owner_hung_up"
            await asyncio.sleep(TICK)

    def _load_voice(self, keys: tuple[str, ...]) -> asyncio.Future:
        self._job = asyncio.ensure_future(asyncio.to_thread(_prepare_voice, self.s, self.voice, keys))
        self._job.add_done_callback(_forget_error)
        return self._job

    async def _main(self) -> str:
        if self.answer:
            self.phone = await self.open_phone(self.s)
            self.emit({"event": "ready", "v": callproto.PROTOCOL_VERSION})
            await self.phone.incoming()
            self.born, self.ringing = self.clock(), True
            self.emit({"event": "incoming"})
            self.voice = await self._load_voice(ANSWER_KEYS)  # not before: they take a lot of memory
        else:
            # The models load in a thread while Telegram connects. If both fail, the phone's code wins.
            job = self._load_voice(OPENING_KEYS)
            self.phone = await self.open_phone(self.s)
            self.voice = await job
            self.emit({"event": "ready", "v": callproto.PROTOCOL_VERSION})
            if self.hangup_asked or self.eof:  # core changed its mind: do not ask Telegram to ring
                raise CallFailed("internal_error")
            self.ringing = True  # the point of no return
            self.emit({"event": "ringing"})
        try:
            await asyncio.wait_for(self.phone.dial(), callproto.RING_SECONDS + DIAL_SLACK_SECONDS)
        except TimeoutError:
            raise CallFailed("media_failed") from None
        self.connected_at = self.clock()
        self.emit({"event": "connected"})
        while True:
            command = await self.inbox.get()
            self.lines -= "say" in command
            if "hangup" in command:
                return "hangup_by_core"
            if "speak" in command:
                parts = speech_chunks(command["speak"])
                self.breakable = True
                await self._speak(callproto.SPEECH_KEY, self.voice.speak, parts)
            elif command["say"] in calltext.LINES:
                await self._speak(command["say"], self.voice.render, [command["say"]])
            else:  # refused: nothing said, nothing listened, call goes on
                self.emit({"event": "refused", "what": "say"})  # the key is never echoed
                continue
            if command["listen"]:
                self.breakable = True
                await self._listen()
            self.breakable = False

    async def _speak(self, key: str, render: Callable[[str], bytes], parts: list[str]) -> None:
        """Say the parts in order, then send one "spoke" with `key`. While one part plays, the next one is
        made in a thread, so there is no pause between them."""

        def make(part: str) -> asyncio.Future:
            task = asyncio.ensure_future(asyncio.to_thread(render, part))
            task.add_done_callback(_forget_error)
            return task

        queue = self.phone.heard
        started, count = 0.0, 0
        upcoming = make(parts[0])
        try:
            for following in [*parts[1:], None]:
                try:
                    pcm = await upcoming
                except Exception:
                    raise CallFailed("audio_failed") from None
                if following is not None:
                    upcoming = make(following)
                # real time, not `clock`: a frozen test clock must not stall the pacing. A part that was made
                # late moves the start on, so what follows it is not sent in a burst to catch up.
                started = max(started, time.monotonic() - count * CHUNK_SECONDS)
                _drain(queue)
                for chunk in _chunks(pcm):
                    # never faster than real time, at most HEAD_START_SECONDS ahead
                    wait = started + count * CHUNK_SECONDS - HEAD_START_SECONDS - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait)
                    await self.phone.send(chunk)
                    count += 1
                    _drain(queue)  # half duplex: while Ahmad speaks, what comes in is its own echo at best
        finally:
            upcoming.cancel()  # not awaited: a hang-up must not wait for a render
        # let the last chunks play out before anything else happens (a hang-up would cut them)
        await asyncio.sleep(max(0.0, started + count * CHUNK_SECONDS - time.monotonic()))
        self.emit({"event": "spoke", "key": key})

    async def _listen(self) -> None:
        await asyncio.sleep(callproto.SETTLE_SECONDS)  # silence after our own voice: no echo is heard
        _drain(self.phone.heard)
        started = time.monotonic()
        limit = callproto.SILENCE_SECONDS + callproto.LISTEN_MAX_SECONDS + TRANSCRIBE_SLACK_SECONDS
        try:
            text = await asyncio.wait_for(
                self.voice.listen(
                    self.phone.heard,
                    start_timeout=callproto.SILENCE_SECONDS,
                    max_seconds=callproto.LISTEN_MAX_SECONDS,
                ),
                limit,
            )
        except TimeoutError:
            text = None  # a listen that never ends is taken as silence
        except Exception:
            raise CallFailed("audio_failed") from None
        if text is None:
            self.emit({"event": "silence"})
        else:
            # `seconds` is the whole listening time (the wait for the owner to start included): the voice
            # returns only the text. This is the only event that ever holds a transcript.
            seconds = round(time.monotonic() - started, 1)
            self.emit({"event": "heard", "text": text[: callproto.MAX_HEARD_CHARS], "seconds": seconds})


async def run(
    s: Settings,
    *,
    commands: asyncio.Queue[bytes | None],
    emit: Callable[[dict], None],
    open_phone: Callable[[Settings], Any] = open_phone,
    voice: Any = None,
    clock: Callable[[], float] = time.monotonic,
    answer: bool = False,
) -> str:
    """One call. Reads command lines from `commands` (None is the end of input, which means hang up) and
    hands every event to `emit`. `open_phone` and `voice` are fakes in tests; `voice` None loads the real
    models. `answer`: wait for the owner's call and pick it up. Always ends
    by emitting `ended` (once, last) and returns its reason."""
    return await _Call(s, commands, emit, open_phone, voice, clock, answer).run()


# --- the process: stdin, the saved stdout, the hard limit ---


class _Writer:
    """The only thing that writes to core. Every line goes through here, so `ended` goes out once and is
    the last line whoever asks for it: the call, the hard-limit timer, or a crash."""

    def __init__(self, out: Any) -> None:
        self._out = out
        self._lock = threading.Lock()
        self._ringing = False
        self._connected_at: float | None = None
        self.ended = False
        self.gone = False  # core's end of the pipe is closed

    def __call__(self, msg: dict) -> None:
        with self._lock:
            self._write(msg)

    def _write(self, msg: dict) -> None:
        if self.ended:
            return
        name = msg.get("event")
        if name in ("ringing", "incoming"):
            self._ringing = True
        elif name == "connected":
            self._connected_at = time.monotonic()
        elif name == "ended":
            self.ended = True
        try:
            self._out.write(callproto.encode(msg))
            self._out.flush()
        except OSError:
            self.gone = True

    def end(self) -> None:
        """Write `ended` unless it is out already: for the timer and for a crash. Gives up on a lock that
        someone holds for more than a second (a write that blocks), so the caller can still exit."""
        if not self._lock.acquire(timeout=1):
            return
        try:
            seconds = 0.0 if self._connected_at is None else round(time.monotonic() - self._connected_at, 1)
            self._write(
                {
                    "event": "ended",
                    "reason": "max_time" if self._ringing else "internal_error",
                    "seconds": seconds,
                }
            )
        finally:
            self._lock.release()


def _pump(stream: Any, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[bytes | None]) -> None:
    """Runs in a thread: standard input, one line at a time, onto the loop's queue. None is the end."""
    limit = callproto.MAX_LINE_BYTES
    try:
        while line := stream.readline(limit + 1):
            if len(line) > limit and not line.endswith(b"\n"):  # too long to be a command: drop all of it
                while (rest := stream.readline(limit + 1)) and not rest.endswith(b"\n"):
                    pass
                continue
            loop.call_soon_threadsafe(queue.put_nowait, line)
    finally:
        with contextlib.suppress(RuntimeError):  # the loop is already closed
            loop.call_soon_threadsafe(queue.put_nowait, None)


def _hard_stop(writer: _Writer) -> None:
    """The child's whole life is over, and the event loop did not end the call (native code wedged it)."""
    writer.end()
    os._exit(4)


def main() -> int:
    """The process entry point. Standard output is the protocol and nothing else: the real one is saved and
    fd 1 is pointed at standard error, so a stray print, or a write by native code, lands where core
    discards it. Standard input goes to a reader thread, and `sys.stdin` becomes an empty file, so that a
    stray input() (a Telethon prompt) ends at once instead of eating protocol lines."""
    keep = os.dup(1)
    os.dup2(2, 1)
    writer = _Writer(os.fdopen(keep, "wb"))
    # The same for standard input, and not only against stray reads: while the reader thread waits on a pipe,
    # Windows blocks anyone who asks what kind of file that pipe is. The C libraries under numpy ask that of
    # fd 0 as they load, so the speech models never loaded (seen on the first real call, 2026-12-23).
    stdin = os.fdopen(os.dup(0), "rb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    sys.stdin = open(os.devnull, encoding="utf-8")
    _quiet_loggers()
    timer = threading.Timer(callproto.HARD_LIMIT_SECONDS, _hard_stop, args=(writer,))
    timer.daemon = True
    answer = "--answer" in sys.argv[1:]
    if not answer:  # waiting for a call has no limit: emit() starts the timer when one comes
        timer.start()
    # No asyncio.run(): it waits for threads that are still loading models, and `ended` is out by then.
    loop = asyncio.new_event_loop()
    commands: asyncio.Queue[bytes | None] = asyncio.Queue()

    def read() -> None:
        _pump(stdin, loop, commands)
        if answer:  # core is gone: no child may stay behind and hold the ringer session, wedged or not
            last = threading.Timer(callproto.EXIT_GRACE_SECONDS, _hard_stop, args=(writer,))
            last.daemon = True
            last.start()

    threading.Thread(target=read, daemon=True).start()

    def emit(msg: dict) -> None:
        if msg["event"] == "incoming":
            timer.start()
        writer(msg)
        if writer.gone:  # core closed its end: the same as the end of input
            commands.put_nowait(None)

    code = 1
    try:
        try:
            s = Settings()
        except Exception:  # a value that does not parse; never repeated, it may be a secret
            writer({"event": "ended", "reason": "not_configured", "seconds": 0})
        else:
            loop.run_until_complete(run(s, commands=commands, emit=emit, answer=answer))
        code = 0
    except Exception:  # noqa: S110  (no message anywhere: a crash is reported by `writer.end()` below)
        pass
    finally:
        writer.end()  # after a normal end this writes nothing
        timer.cancel()
        sys.stderr.flush()
    return code


if __name__ == "__main__":
    # os._exit: a native thread or a model that is still loading must not keep the process alive, because
    # core holds the ringer lock until the child has exited
    os._exit(main())
