"""The call child (ahmad.core.callproc). A FakePhone and a fake voice stand in for Telegram and the speech
models: no network, no Telegram, no sound device, no model. The real process is started only by the tests that
check what it writes on standard output, and it too runs on fakes."""

import asyncio
import gc
import io
import json
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from fakephone import FakeClient, FakePhone, install, ringer_settings

import ahmad.core
from ahmad import brains
from ahmad.core import callproc, callproto, calltext, ringer
from ahmad.core.callproc import CallFailed

ROOT = Path(__file__).resolve().parents[1]
PCM = b"\x01\x00" * 240 * 3  # three 10 ms chunks of 24 kHz mono
TRANSCRIPT = "zq-transcript-marker turn on the lights"
LEAK = "zq-exception-marker api hash and access"
SAY_MARKER = "zq-say-marker free text"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(callproc, "TICK", 0.005)
    monkeypatch.setattr(callproto, "SETTLE_SECONDS", 0.01)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeVoice:
    """What the child needs from the speech side: render(key), speak(text) and an async listen()."""

    def __init__(self, texts=(), pcm=PCM):
        self.texts = list(texts)  # what the owner says, one for each listen; None is silence
        self.pcm = pcm
        self.rendered: list[str] = []
        self.spoken: list[str] = []
        self.listens: list[tuple[float, float]] = []
        self.queued_at_listen: list[int] = []

    def render(self, key):
        self.rendered.append(key)
        return self.pcm

    def speak(self, text):
        self.spoken.append(text)
        return self.pcm

    async def listen(self, pcm_in, *, start_timeout, max_seconds):
        self.queued_at_listen.append(pcm_in.qsize())
        self.listens.append((start_timeout, max_seconds))
        return self.texts.pop(0) if self.texts else None


class Call:
    """Runs callproc.run in the test's loop. Every event goes through callproto.encode and decode_event, so a
    test also proves that the child only writes lines that core accepts."""

    def __init__(self, settings, *, phone=None, voice=None, clock=None, open_phone=None, answer=False):
        self.settings, self.answer = settings, answer
        self.phone = phone or FakePhone()
        self.voice = voice or FakeVoice()
        self.clock = clock or time.monotonic
        self.wire: list[bytes] = []
        self.commands: asyncio.Queue = asyncio.Queue()
        self._open = open_phone or self._plain_open
        self.task: asyncio.Future | None = None

    async def _plain_open(self, s):
        return self.phone

    def emit(self, msg):
        self.wire.append(callproto.encode(msg))

    @property
    def events(self):
        return [callproto.decode_event(w) for w in self.wire]

    @property
    def names(self):
        return [e["event"] for e in self.events]

    def send(self, msg):
        self.commands.put_nowait(callproto.encode(msg))

    def start(self):
        self.task = asyncio.ensure_future(
            callproc.run(
                self.settings,
                commands=self.commands,
                emit=self.emit,
                open_phone=self._open,
                voice=self.voice,
                clock=self.clock,
                answer=self.answer,
            )
        )
        return self

    async def up(self):
        """Start, and wait for the connection: core sends its commands only after `connected`, and a hang-up
        that comes sooner is, by design, not ordered behind the commands."""
        self.start()
        await self.until("connected")
        return self

    async def until(self, name, count=1, timeout=5.0):
        async def wait():
            while self.names.count(name) < count:
                await asyncio.sleep(0.002)

        await asyncio.wait_for(wait(), timeout)

    async def finish(self, timeout=5.0):
        return await asyncio.wait_for(self.task, timeout)

    def ended(self):
        last = self.events[-1]
        assert last["event"] == "ended"
        assert self.names.count("ended") == 1  # once, and last
        return last


async def hang(*_):
    await asyncio.Event().wait()


# --- the dialogue ---


async def test_full_dialogue_emits_events_in_order(settings):
    call = await Call(settings, voice=FakeVoice(["no"])).up()
    call.send({"say": "alert_urgent", "listen": True})
    await call.until("heard")
    call.send({"say": "sorted"})
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    assert await call.finish() == "hangup_by_core"
    assert call.names == ["ready", "ringing", "connected", "spoke", "heard", "spoke", "spoke", "ended"]
    events = call.events
    assert events[0] == {"event": "ready", "v": callproto.PROTOCOL_VERSION}
    assert [e["key"] for e in events if e["event"] == "spoke"] == ["alert_urgent", "sorted", "goodbye"]
    assert events[4]["text"] == "no" and events[4]["seconds"] >= 0
    assert call.ended()["reason"] == "hangup_by_core"
    assert call.phone.calls == ["dial", "hang_up", "close"]
    assert len(call.phone.sent) == 9 and {len(c) for c in call.phone.sent} == {480}
    # the opening lines are rendered before the phone rings, then each line is looked up by its key
    assert call.voice.rendered == [*callproc.OPENING_KEYS, "alert_urgent", "sorted", "goodbye"]
    assert call.voice.listens == [(callproto.SILENCE_SECONDS, callproto.LISTEN_MAX_SECONDS)]


async def test_every_line_of_the_table_can_be_said(settings):
    call = await Call(settings).up()
    for key in calltext.LINES:
        call.send({"say": key})
    call.send({"hangup": True})
    await call.finish()
    assert [e["key"] for e in call.events if e["event"] == "spoke"] == list(calltext.LINES)


async def test_child_refuses_unknown_say_text(settings):
    call = await Call(settings).up()
    call.send({"say": SAY_MARKER, "listen": True})
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    await call.finish()
    assert call.names == ["ready", "ringing", "connected", "refused", "spoke", "ended"]
    assert call.events[3] == {"event": "refused", "what": "say"}
    assert len(call.phone.sent) == 3  # only "goodbye" went out
    assert call.voice.listens == [] and SAY_MARKER not in call.voice.rendered  # nothing spoken, nothing heard
    assert not any(SAY_MARKER.encode() in w for w in call.wire)  # the key is not echoed


async def test_unknown_commands_are_refused_without_effect(settings):
    call = await Call(settings).up()
    for junk in (
        b"not json at all\n",
        b'{"run": "calc.exe"}\n',
        b'{"say": 5}\n',
        b'{"say": "goodbye", "listen": "yes"}\n',
        b'{"say": "goodbye", "hangup": true}\n',
        b'{"hangup": false}\n',
        b'{"speak": ""}\n',
        b'{"speak": "hi", "say": "goodbye"}\n',
        b'["say", "goodbye"]\n',
        b"\xff\xfe\n",
        b"{" * 5000 + b"\n",
    ):
        call.commands.put_nowait(junk)
    call.send({"say": "still_on_it"})
    call.send({"hangup": True})
    await call.finish()
    # none of the junk was spoken, none ended the call, none got an answer, and the call went on
    assert call.names == ["ready", "ringing", "connected", "spoke", "ended"]
    assert call.events[3]["key"] == "still_on_it" and len(call.phone.sent) == 3


async def test_hangup_command_waits_for_the_goodbye_before_ending(settings):
    call = await Call(settings).up()
    call.send({"say": "goodbye"})
    call.send({"hangup": True})  # core sends them back to back
    await call.finish()
    assert call.names == ["ready", "ringing", "connected", "spoke", "ended"]
    assert len(call.phone.sent) == 3 and call.phone.calls == ["dial", "hang_up", "close"]


async def test_silence_ends_the_call(settings):
    call = await Call(settings, voice=FakeVoice([None])).up()
    call.send({"say": "alert_calm", "listen": True})
    await call.until("silence")
    assert call.voice.listens == [(callproto.SILENCE_SECONDS, callproto.LISTEN_MAX_SECONDS)]
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    await call.finish()
    assert call.names[3:] == ["spoke", "silence", "spoke", "ended"]


async def test_an_empty_transcript_is_heard_not_silence(settings):
    call = await Call(settings, voice=FakeVoice([""])).up()
    call.send({"say": "alert_calm", "listen": True})
    await call.until("heard")
    assert call.events[-1]["text"] == ""
    call.send({"hangup": True})
    await call.finish()


async def test_there_is_no_limit_on_the_number_of_exchanges(settings):
    call = await Call(settings, voice=FakeVoice(["a", "b", "c", "d", "e"])).up()
    for _ in range(5):
        call.send({"say": "didnt_catch", "listen": True})
    call.send({"hangup": True})
    await call.finish()
    assert len(call.voice.listens) == 5 and call.names.count("heard") == 5


# --- free text ---

LONG = "First sentence here. Second sentence here. Third sentence here."


def piece(n, chunks=3):
    return bytes([n, 0]) * 240 * chunks


class PartVoice(FakeVoice):
    """A different sound for each part; `made` notes how much had been sent when each part was made."""

    def __init__(self, phone, texts=(), chunks=3):
        super().__init__(texts)
        self.phone, self.size, self.made = phone, chunks, []

    def speak(self, text):
        self.spoken.append(text)
        self.made.append(len(self.phone.sent))
        return piece(len(self.spoken), self.size)


async def test_speak_plays_the_parts_in_order_with_one_spoke_and_then_listens(settings):
    phone = FakePhone()
    call = await Call(settings, phone=phone, voice=PartVoice(phone, ["yes"], chunks=40)).up()
    call.send({"speak": LONG, "listen": True})
    await call.until("heard")
    call.send({"hangup": True})
    await call.finish()
    assert call.voice.spoken == ["First sentence here.", "Second sentence here.", "Third sentence here."]
    assert b"".join(phone.sent) == piece(1, 40) + piece(2, 40) + piece(3, 40)
    assert call.voice.made[1] < 40  # the second part was made while the first one was playing
    assert call.names[3:] == ["spoke", "heard", "ended"]
    assert call.events[3] == {"event": "spoke", "key": callproto.SPEECH_KEY}
    assert call.voice.rendered == list(callproc.OPENING_KEYS)  # free text never goes by the cached lines


async def test_speak_without_listen_does_not_listen(settings):
    call = await Call(settings).up()
    call.send({"speak": "Hello there."})
    await call.until("spoke")
    call.send({"hangup": True})
    await call.finish()
    assert call.names[3:] == ["spoke", "ended"] and call.voice.listens == []


async def test_owner_hangup_during_a_long_text_ends_at_once(settings):
    phone = FakePhone()
    call = await Call(settings, phone=phone, voice=PartVoice(phone, chunks=300)).up()
    call.send({"speak": LONG, "listen": True})
    await asyncio.sleep(0.05)
    phone.owner_hangs_up()
    assert await call.finish(timeout=1) == "owner_hung_up"
    assert len(phone.sent) < 100 and "spoke" not in call.names


async def test_a_hangup_does_not_wait_for_a_render(settings):
    release = threading.Event()

    class Blocked(FakeVoice):
        def speak(self, text):
            release.wait(10)
            return PCM

    call = await Call(settings, voice=Blocked()).up()
    call.send({"speak": "Hello there."})
    await asyncio.sleep(0.05)
    call.phone.owner_hangs_up()
    try:
        assert await call.finish(timeout=1) == "owner_hung_up"
    finally:
        release.set()


@pytest.mark.parametrize("hang_up", [False, True])
async def test_free_text_never_leaves_the_child(settings, caplog, capsys, hang_up):
    """The part that is made ahead fails, with the text in its error. With `hang_up` nobody waits for it."""
    failed = threading.Event()

    class Broken(FakeVoice):
        def speak(self, text):
            if "Second" in text:
                failed.set()
                raise RuntimeError(text)
            return piece(1, 100)

    caplog.set_level(10)
    call = await Call(settings, voice=Broken()).up()
    call.send({"speak": f"First {SAY_MARKER}. Second {SAY_MARKER}.", "listen": True})
    if hang_up:
        await asyncio.to_thread(failed.wait, 5)
        await asyncio.sleep(0.05)
        call.phone.owner_hangs_up()
    reason = "owner_hung_up" if hang_up else "audio_failed"
    assert await call.finish() == reason
    call.task = None
    gc.collect()  # a task whose error nobody fetched complains when it is collected
    await asyncio.sleep(0)
    out, err = capsys.readouterr()
    assert not any(b"zq-" in w for w in call.wire)
    assert "zq-" not in caplog.text and "zq-" not in out and "zq-" not in err
    assert "never retrieved" not in caplog.text


@pytest.mark.parametrize("char", ["\U0001f600", "\x00", '"'])  # 4, 6 and 2 bytes on the wire
async def test_the_longest_transcript_still_fits_one_protocol_line(settings, char):
    call = await Call(settings, voice=FakeVoice([char * 600])).up()
    call.send({"say": "didnt_catch", "listen": True})
    await call.until("heard")
    assert len(call.wire[-1]) <= callproto.MAX_LINE_BYTES and len(call.events[-1]["text"]) == 500
    call.send({"hangup": True})
    assert await call.finish() == "hangup_by_core"


async def test_a_long_transcript_is_cut(settings):
    call = await Call(settings, voice=FakeVoice(["ab" * 400])).up()
    call.send({"say": "didnt_catch", "listen": True})
    await call.until("heard")
    assert len(call.events[-1]["text"]) == callproto.MAX_HEARD_CHARS
    call.send({"hangup": True})
    await call.finish()


# --- audio: pacing and half duplex ---


class TimedPhone(FakePhone):
    def __init__(self):
        super().__init__()
        self.at: list[float] = []

    async def send(self, pcm):
        self.at.append(time.monotonic())
        await super().send(pcm)


async def test_audio_is_paced_in_real_time_in_10ms_chunks(settings):
    chunks = 60  # 0.6 s of speech
    odd_tail = b"\x01\x00" * 240 * chunks + b"\x01\x00" * 7  # a tail that is not a whole chunk
    call = await Call(settings, phone=TimedPhone(), voice=FakeVoice(pcm=odd_tail)).up()
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    await call.finish()
    at, sent = call.phone.at, call.phone.sent
    assert len(sent) == chunks + 1 and {len(c) for c in sent} == {callproc.CHUNK_BYTES}  # padded, all whole
    assert sent[-1].endswith(b"\0")  # the padding is silence
    for i, t in enumerate(at):  # never faster than real time with a head start of 200 ms
        assert t - at[0] >= i * 0.01 - callproc.HEAD_START_SECONDS - 0.035
    assert at[-1] - at[0] > 0.3  # and it did not simply send everything at once
    assert at[20] - at[0] < 0.1  # the head start itself was used


class EchoPhone(FakePhone):
    """Every chunk sent comes back in `heard`, like a speaker that leaks into the microphone."""

    async def send(self, pcm):
        await super().send(pcm)
        self.heard.put_nowait(b"echo")


class EchoVoice(FakeVoice):
    async def listen(self, pcm_in, *, start_timeout, max_seconds):
        self.queued_at_listen.append(pcm_in.qsize())
        return (await asyncio.wait_for(pcm_in.get(), 1)).decode()  # the first thing that arrives


async def test_nothing_is_waiting_when_the_listening_begins(settings, monkeypatch):
    monkeypatch.setattr(callproto, "SETTLE_SECONDS", 0.05)
    voice = FakeVoice(["yes"])
    call = await Call(settings, phone=EchoPhone(), voice=voice).up()  # every chunk sent comes back as echo
    call.send({"say": "alert_urgent", "listen": True})
    await call.until("spoke")
    call.phone.owner_says(b"late-echo")  # inside the settle time: still the speaker's tail
    await call.until("heard")
    assert voice.queued_at_listen == [0]
    call.send({"hangup": True})
    await call.finish()


async def test_echo_never_reaches_the_listener(settings, monkeypatch):
    monkeypatch.setattr(callproto, "SETTLE_SECONDS", 0.05)
    call = await Call(settings, phone=EchoPhone(), voice=EchoVoice()).up()
    call.send({"say": "alert_urgent", "listen": True})
    await call.until("spoke")
    await asyncio.sleep(0.01)
    call.phone.owner_says(b"late-echo")
    await asyncio.sleep(0.07)  # the settle time passes, then the listening begins and waits
    call.phone.owner_says(b"yes")
    await call.until("heard")
    assert call.events[-1]["text"] == "yes"  # not "echo" and not "late-echo"
    call.send({"hangup": True})
    await call.finish()


# --- how it ends ---


@pytest.mark.parametrize("code", ["declined", "busy", "no_answer", "ring_failed", "media_failed"])
async def test_decline_busy_and_no_answer_map_to_codes(settings, code):
    call = Call(settings, phone=FakePhone(fail=code)).start()
    assert await call.finish() == code
    assert call.names == ["ready", "ringing", "ended"]  # it rang, so no "connected"
    assert call.ended() == {"event": "ended", "reason": code, "seconds": 0}
    assert call.phone.calls == ["dial", "hang_up", "close"]


class DeclinedAndDiscarded(FakePhone):
    async def dial(self):
        self.hung_up.set()  # the hang-up update arrives together with the decline
        raise CallFailed("declined")


async def test_a_hangup_update_during_the_ring_does_not_override_the_dial_outcome(settings):
    call = Call(settings, phone=DeclinedAndDiscarded()).start()
    assert await call.finish() == "declined"


async def test_media_failure_maps_to_media_failed(settings):
    call = Call(settings, phone=FakePhone(fail="media_failed")).start()
    assert await call.finish() == "media_failed"
    assert call.names == ["ready", "ringing", "ended"]


async def test_a_dial_that_never_ends_is_media_failed(settings, monkeypatch):
    monkeypatch.setattr(callproto, "RING_SECONDS", 0.02)
    monkeypatch.setattr(callproc, "DIAL_SLACK_SECONDS", 0.02)

    class Stuck(FakePhone):
        async def dial(self):
            await asyncio.sleep(3600)

    call = Call(settings, phone=Stuck()).start()
    assert await call.finish() == "media_failed"
    assert call.names == ["ready", "ringing", "ended"]


async def test_owner_hangup_ends_with_owner_hung_up(settings):
    call = Call(settings).start()
    await call.until("connected")
    call.phone.owner_hangs_up()
    assert await call.finish() == "owner_hung_up"
    assert call.names == ["ready", "ringing", "connected", "ended"]
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_owner_hangup_while_speaking_stops_the_speech(settings):
    call = Call(settings, voice=FakeVoice(pcm=b"\x01\x00" * 240 * 300)).start()  # a three second line
    call.send({"say": "alert_urgent", "listen": True})
    await call.until("connected")
    await asyncio.sleep(0.05)
    call.phone.owner_hangs_up()
    assert await call.finish(timeout=1) == "owner_hung_up"
    assert len(call.phone.sent) < 100 and "spoke" not in call.names


async def test_stdin_end_means_hangup(settings):
    call = Call(settings).start()
    await call.until("connected")
    call.commands.put_nowait(None)  # core died: the pipe closed
    assert await call.finish() == "hangup_by_core"
    assert call.names == ["ready", "ringing", "connected", "ended"]
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_stdin_end_means_hangup_during_the_ring(settings):
    class Ringing(FakePhone):
        async def dial(self):
            await super().dial()
            await asyncio.sleep(3600)

    call = Call(settings, phone=Ringing()).start()
    await call.until("ringing")
    call.commands.put_nowait(None)
    assert await call.finish() == "hangup_by_core"  # the phone may already ring, so this is a real hang-up
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_stdin_end_before_ringing_ends_without_ringing(settings):
    gate = asyncio.Event()

    async def slow_open(s):
        await gate.wait()
        return call.phone

    call = Call(settings, open_phone=slow_open).start()
    call.commands.put_nowait(None)
    # before "ringing" the child may only send the allowed codes, and it never asks Telegram to ring
    assert await call.finish() == "internal_error"
    assert call.names == ["ended"]


async def test_a_hangup_command_before_ringing_stops_the_ring(settings):
    gate = asyncio.Event()

    async def slow_open(s):
        await gate.wait()
        return call.phone

    call = Call(settings, open_phone=slow_open).start()
    call.send({"hangup": True})
    await asyncio.sleep(0.05)
    gate.set()
    assert await call.finish() == "internal_error"
    assert "ringing" not in call.names and "dial" not in call.phone.calls


async def test_max_call_time_hangs_up(settings):
    clock = Clock()
    call = Call(settings, clock=clock).start()
    await call.until("connected")
    clock.now += callproto.MAX_CALL_SECONDS - 1
    await asyncio.sleep(0.05)
    assert not call.task.done()  # a second short of the limit: the call goes on
    clock.now += 2
    assert await call.finish() == "max_time"
    assert call.ended()["seconds"] == callproto.MAX_CALL_SECONDS + 1
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_max_call_time_counts_from_connected_not_from_the_start(settings):
    clock = Clock()

    class SlowRing(FakePhone):
        async def dial(self):
            clock.now += 100  # a long ring: not part of the call
            await super().dial()

    call = Call(settings, phone=SlowRing(), clock=clock).start()
    await call.until("connected")
    clock.now += callproto.MAX_CALL_SECONDS - 50
    await asyncio.sleep(0.05)
    assert not call.task.done()
    call.send({"hangup": True})
    await call.finish()


async def test_hard_limit_ends_the_child(settings):
    """The child's whole life is HARD_LIMIT_SECONDS. Here the call never reaches MAX_CALL_SECONDS: only the
    hard limit can end it."""
    clock = Clock()

    class SlowPhone(FakePhone):
        async def dial(self):
            clock.now += 200  # a ring and a connection that took very long
            await super().dial()

    class SlowVoice(FakeVoice):
        async def listen(self, *a, **k):
            clock.now += 361  # 561 s since the start, but only 361 s of call
            return "no"

    call = await Call(settings, phone=SlowPhone(), voice=SlowVoice(), clock=clock).up()
    call.send({"say": "alert_urgent", "listen": True})
    assert await call.finish() == "max_time"
    ended = call.ended()
    assert ended["reason"] == "max_time" and ended["seconds"] == 361
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_hard_limit_before_ringing_is_an_internal_error(settings):
    clock = Clock()
    call = Call(settings, clock=clock, open_phone=hang).start()
    await asyncio.sleep(0.02)
    clock.now += callproto.HARD_LIMIT_SECONDS
    assert await call.finish() == "internal_error"
    assert call.names == ["ended"]  # a code the child may send before "ringing"


async def test_not_signed_in_is_reported_before_ringing(settings):
    async def not_signed_in(s):
        raise CallFailed("not_signed_in")

    call = Call(settings, open_phone=not_signed_in).start()
    assert await call.finish() == "not_signed_in"
    assert call.names == ["ended"]  # no "ready", no "ringing": Telegram was never asked to ring
    assert call.ended() == {"event": "ended", "reason": "not_signed_in", "seconds": 0}


@pytest.mark.parametrize("code", sorted(callproto.CHILD_REASONS))
async def test_before_ringing_only_the_allowed_codes_are_sent(settings, code):
    async def fails(s):
        raise CallFailed(code)

    call = Call(settings, open_phone=fails).start()
    got = await call.finish()
    assert got == (code if code in callproc._BEFORE_RINGING else "internal_error")
    assert call.names == ["ended"]


@pytest.mark.parametrize("code", sorted(callproto.CHILD_REASONS))
async def test_after_ringing_every_child_code_goes_through(settings, code):
    call = Call(settings, phone=FakePhone(fail=code)).start()
    assert await call.finish() == code


async def test_a_code_that_is_not_a_reason_becomes_internal_error(settings):
    call = Call(settings, phone=FakePhone(fail="child_died")).start()  # a core-only code
    assert await call.finish() == "internal_error"


# --- loading the speech side ---


def stub_callaudio(monkeypatch, voice_class):
    mod = types.ModuleType("ahmad.core.callaudio")
    mod.Voice = voice_class
    monkeypatch.setitem(sys.modules, "ahmad.core.callaudio", mod)
    monkeypatch.setattr(ahmad.core, "callaudio", mod, raising=False)  # `from ahmad.core import callaudio`


async def test_the_voice_is_loaded_from_the_models_folder_and_the_openings_rendered_before_ready(
    settings, monkeypatch
):
    made = []

    class Voice(FakeVoice):
        def __init__(self, models, voice):
            super().__init__()
            made.append((models, voice))

    stub_callaudio(monkeypatch, Voice)
    call = Call(settings)
    call.voice = None  # the real path: callproc builds the voice itself
    call.start()
    await call.until("connected")
    assert made == [(settings.models_dir, "bm_george")]  # the voice of the laptop
    call.send({"hangup": True})
    await call.finish()
    assert call.names[:2] == ["ready", "ringing"]


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda models, voice: (_ for _ in ()).throw(FileNotFoundError(LEAK)), "models_missing"),
        (lambda models, voice: (_ for _ in ()).throw(RuntimeError(LEAK)), "models_missing"),
        (lambda models, voice: (_ for _ in ()).throw(ImportError(LEAK)), "internal_error"),
    ],
)
async def test_models_that_cannot_load_end_before_ringing(settings, monkeypatch, caplog, make, reason):
    stub_callaudio(monkeypatch, make)
    call = Call(settings)
    call.voice = None
    call.start()
    assert await call.finish() == reason
    assert call.names == ["ended"]
    assert not any(LEAK.encode() in w for w in call.wire) and LEAK not in caplog.text


async def test_the_missing_calls_extra_is_an_internal_error(settings, monkeypatch):
    monkeypatch.setitem(sys.modules, "ahmad.core.callaudio", None)  # an import of it fails
    monkeypatch.delattr(ahmad.core, "callaudio", raising=False)
    call = Call(settings)
    call.voice = None
    call.start()
    assert await call.finish() == "internal_error" and call.names == ["ended"]


async def test_a_voice_that_cannot_render_the_openings_is_audio_failed(settings):
    class Broken(FakeVoice):
        def render(self, key):
            raise RuntimeError(LEAK)

    call = Call(settings, voice=Broken()).start()
    assert await call.finish() == "audio_failed"
    assert call.names == ["ended"] and call.phone.calls == ["close"]  # the phone that was opened is closed


# --- nothing about a failure, and nothing the owner said, leaves the child except as fixed codes ---


class Boom:
    """A voice or a phone that raises an exception whose text is a secret."""

    def __init__(self, where):
        self.where = where

    def maybe(self, where):
        if where == self.where:
            raise RuntimeError(LEAK)


@pytest.mark.parametrize(
    ("where", "reason"),
    [
        ("open", "internal_error"),
        ("dial", "internal_error"),
        ("send", "internal_error"),
        ("render", "audio_failed"),
        ("listen", "audio_failed"),
    ],
)
async def test_error_text_never_leaves_the_child(settings, caplog, capsys, where, reason):
    boom = Boom(where)

    class Phone(FakePhone):
        async def dial(self):
            boom.maybe("dial")

        async def send(self, pcm):
            boom.maybe("send")

    class Voice(FakeVoice):
        def render(self, key):
            if key == "goodbye":
                boom.maybe("render")
            return super().render(key)

        async def listen(self, *a, **k):
            boom.maybe("listen")

    async def open_phone(s):
        boom.maybe("open")
        return call.phone

    call = Call(settings, phone=Phone(), voice=Voice(), open_phone=open_phone).start()
    call.send({"say": "alert_urgent", "listen": True})
    call.send({"say": "goodbye"})
    assert await call.finish() == reason
    out, err = capsys.readouterr()
    assert not any(LEAK.encode() in w for w in call.wire)
    assert LEAK not in caplog.text and LEAK not in out and LEAK not in err
    assert call.ended()["reason"] == reason


async def test_the_transcript_is_only_ever_in_heard_text(settings, caplog, capsys, tmp_path):
    call = await Call(settings, voice=FakeVoice([TRANSCRIPT, TRANSCRIPT + " again"])).up()
    call.send({"say": "alert_urgent", "listen": True})
    await call.until("heard")
    call.send({"say": SAY_MARKER, "listen": True})  # a refused say does not echo or keep anything either
    call.send({"say": "didnt_catch", "listen": True})
    await call.until("heard", 2)
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    await call.finish()
    for event in call.events:
        text = json.dumps(event, ensure_ascii=False)
        if event["event"] == "heard":
            assert {k for k in event if "zq-" in str(event[k])} == {"text"}  # no other field holds it
        else:
            assert "zq-" not in text
    out, err = capsys.readouterr()
    assert "zq-" not in caplog.text and "zq-" not in out and "zq-" not in err
    # and nothing was written on disk (the settings, and so every folder the child could use, are in tmp_path)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"zq-transcript-marker" not in path.read_bytes()


# --- standard input ---


async def test_the_stdin_reader_cuts_long_lines_and_marks_the_end(settings):
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    good = b'{"hangup": true}\n'
    data = good + b"x" * 5000 + b"\n" + b'{"say": "goodbye"}\n' + b"y" * 9000  # ends inside a long line
    await asyncio.to_thread(callproc._pump, io.BytesIO(data), loop, queue)
    got = [queue.get_nowait() for _ in range(queue.qsize())]
    assert got == [good, b'{"say": "goodbye"}\n', None]  # the tail of a long line is not taken for a line


# --- the real process: only on fakes ---

DRIVER = r"""
import asyncio, ctypes, functools, msvcrt, os, sys, time
from ahmad.core import callproc, callproto

sys.path.insert(0, "tests")  # it runs in the repository
from fakephone import FakePhone

mode = sys.argv[1]
if mode not in ("dialogue", "answer"):
    callproto.HARD_LIMIT_SECONDS = 1.5
    callproto.EXIT_GRACE_SECONDS = 0.5

class Voice:
    def render(self, key):
        sys.stdout.flush()  # os._exit() skips the flush that interpreter shutdown would do: show stray text
        return b"\x01\x00" * 240 * 3
    async def listen(self, pcm_in, *, start_timeout, max_seconds):
        return "zq-transcript-marker no"

async def open_phone(s):
    if mode == "dialogue":
        print("STRAY PRINT")
        sys.stdout.write("STRAY WRITE\n")
        sys.stdout.flush()  # os._exit() skips the flush that interpreter shutdown would do
        os.write(1, b"RAW FD WRITE\r\n")
        print("STDIN-EMPTY" if sys.stdin.read(1) == "" else "STDIN-HAS-DATA", file=sys.stderr)
        # what a native library does as it loads; on the pipe itself this hangs while a thread reads from it
        await asyncio.sleep(0.3)
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetStdHandle.restype, kernel.GetFileType.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        for handle in (kernel.GetStdHandle(-10), msvcrt.get_osfhandle(0)):
            print("STDIN-TYPE", kernel.GetFileType(handle), file=sys.stderr)
        return FakePhone()
    if mode == "answer":
        callproto.EXIT_GRACE_SECONDS = 0.5
        callproto.HARD_LIMIT_SECONDS = 0.5  # must not count while it waits

        class Phone(FakePhone):
            async def incoming(self):
                await asyncio.sleep(1.5)
                time.sleep(3600)  # wedged: only the thread that reads standard input can end the child

        return Phone()
    if mode == "asyncio":
        await asyncio.sleep(3600)  # the hard limit of the event loop ends this
    time.sleep(3600)  # "wedge": the event loop is blocked, and only the timer thread can end the child

callproc.run = functools.partial(callproc.run, open_phone=open_phone, voice=Voice())
os._exit(callproc.main())  # as the real __main__ guard does: no interpreter shutdown
"""


def child(tmp_path, mode, *args):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in brains.CHILD_ENV if k in os.environ}  # what core gives the child
    env.update(
        USERPROFILE=str(home),
        HOMEDRIVE=home.drive,
        HOMEPATH=str(home)[len(home.drive) :],
        PYTHONUTF8="1",
        PROGRAMDATA=str(tmp_path),
    )  # the real ahmad.env of whoever runs the tests must not be read
    err = (tmp_path / f"{mode}.err").open("wb")
    proc = subprocess.Popen(  # noqa: S603 - fixed code, our interpreter
        [sys.executable, "-X", "utf8", "-c", DRIVER, mode, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=err,
        cwd=ROOT,
        env=env,
    )
    watchdog = threading.Timer(60, proc.kill)  # a hung child must not hang the suite
    watchdog.start()
    return proc, watchdog, tmp_path / f"{mode}.err"


def read_until(proc, marker):
    """The protocol lines up to and including the first one that contains `marker`."""
    lines = []
    while line := proc.stdout.readline():
        lines.append(line)
        if marker in line:
            break
    return lines


def test_stdout_is_protocol_only_even_after_a_stray_print_and_a_raw_fd_write(tmp_path):
    proc, watchdog, err_path = child(tmp_path, "dialogue")
    try:
        proc.stdin.write(callproto.encode({"say": "alert_urgent", "listen": True}))
        proc.stdin.flush()
        lines = read_until(proc, b'"heard"')
        proc.stdin.write(callproto.encode({"say": "goodbye"}) + callproto.encode({"hangup": True}))
        proc.stdin.flush()
        lines += read_until(proc, b'"ended"')
        assert proc.wait(timeout=30) == 0
    finally:
        watchdog.cancel()
        proc.kill()
        proc.stdout.close()
        proc.stdin.close()
    raw = b"".join(lines)
    events = [callproto.decode_event(line) for line in lines]  # every line is a valid protocol line
    assert b"\r" not in raw  # LF only, and the raw write that had a CR never got in
    assert [e["event"] for e in events] == [
        "ready",
        "ringing",
        "connected",
        "spoke",
        "heard",
        "spoke",
        "ended",
    ]
    assert not any(w in raw for w in (b"STRAY", b"RAW FD"))
    err = err_path.read_bytes()
    assert b"STRAY PRINT" in err and b"STRAY WRITE" in err and b"RAW FD WRITE" in err  # they went to stderr
    assert b"STDIN-EMPTY" in err  # a stray input() would have got the end of the file, not protocol lines
    assert err.count(b"STDIN-TYPE 2") == 2  # a device (NUL), not the protocol pipe: see main()
    assert b"zq-transcript-marker" not in err  # the transcript is not in the child's logs either
    heard = next(e for e in events if e["event"] == "heard")
    assert heard["text"] == "zq-transcript-marker no"
    assert all("zq-" not in json.dumps(e) for e in events if e["event"] != "heard")


@pytest.mark.parametrize(("mode", "code"), [("asyncio", 0), ("wedge", 4)])
def test_the_child_exits_by_itself_at_the_hard_limit(tmp_path, mode, code):
    """With the limit shortened to 1.5 s: the event loop ends the call at the limit minus the grace time, or
    the timer thread does it when native code has blocked the loop (exit code 4), and `ended` comes first."""
    started = time.monotonic()
    proc, watchdog, _ = child(tmp_path, mode)
    try:
        lines = read_until(proc, b'"ended"')
        assert proc.wait(timeout=30) == code
    finally:
        watchdog.cancel()
        proc.kill()
        proc.stdout.close()
        proc.stdin.close()
    assert 0.9 < time.monotonic() - started < 20
    assert [callproto.decode_event(line) for line in lines] == [
        {"event": "ended", "reason": "internal_error", "seconds": 0}
    ]  # never rang, so only a code that is allowed before "ringing"


def test_importing_the_child_pulls_in_no_heavy_module():
    code = (
        "import sys, ahmad.core.callproc\n"
        "heavy = {'telethon', 'pytgcalls', 'ntgcalls', 'numpy', 'faster_whisper', 'kokoro_onnx'}\n"
        "found = heavy & {m.split('.')[0] for m in sys.modules}\n"
        "assert not found, found\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)  # noqa: S603 - fixed code


# --- the real phone is built and driven here only on stubs: see test_callphone.py for its details ---


async def test_notice_flag_set_before_start_and_owner_seeded_with_a_list(settings, monkeypatch):
    calls = install(monkeypatch)
    client = FakeClient()
    monkeypatch.setattr(ringer, "client", lambda s, *, listen=False: (seen.append(listen), client)[1])
    seen: list = []
    s = ringer_settings(settings)
    phone = await callproc.open_phone(s)
    assert seen == [True]  # updates on: without them play() could only time out
    assert isinstance(phone, callproc.TelegramPhone)
    from fakephone import OWNER_ID  # the id and the hash the ringer holds for the owner

    assert len(client.session.entities) == 1
    (seeded,) = client.session.entities
    assert isinstance(seeded, list) and len(seeded) == 1  # a list: a single object would store nothing
    assert (seeded[0].id, seeded[0].access_hash) == ringer.owner(s)
    assert seeded[0].id == OWNER_ID
    # order: connect, authorisation check, seeding, then PyTgCalls is built and started with the flag set
    assert client.log == ["connect", "authorized?", "seed", "PyTgCalls()", ("start", True)]
    assert calls.instances[0].notice_at_construction is True


async def test_registers_only_two_handlers(settings, monkeypatch):
    calls = install(monkeypatch)
    monkeypatch.setattr(ringer, "client", lambda s, *, listen=False: FakeClient())
    await callproc.open_phone(ringer_settings(settings))
    handlers = calls.instances[0].handlers
    assert [flt[0] for flt, _ in handlers] == ["stream_frame", "chat_update"]  # incoming frames, hang-up


async def test_loggers_are_critical(settings, monkeypatch):
    import logging

    for name in ("pytgcalls", "telethon"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    install(monkeypatch)
    monkeypatch.setattr(ringer, "client", lambda s, *, listen=False: FakeClient())
    await callproc.open_phone(ringer_settings(settings))
    for name in ("pytgcalls", "telethon"):
        assert logging.getLogger(name).level == logging.CRITICAL


async def test_a_hangup_from_core_cuts_a_long_text_short(settings):
    phone = FakePhone()
    call = await Call(settings, phone=phone, voice=PartVoice(phone, chunks=300)).up()
    call.send({"speak": LONG, "listen": True})
    await asyncio.sleep(0.05)
    call.send({"hangup": True})
    assert await call.finish(timeout=1) == "hangup_by_core"
    assert "spoke" not in call.names and phone.calls == ["dial", "hang_up", "close"]


async def test_a_hangup_from_core_drops_the_texts_still_waiting(settings):
    phone = FakePhone()
    call = await Call(settings, phone=phone, voice=PartVoice(phone, chunks=300)).up()
    for _ in range(3):
        call.send({"speak": LONG, "listen": False})
    await asyncio.sleep(0.05)
    call.send({"hangup": True})
    assert await call.finish(timeout=1) == "hangup_by_core"
    assert "spoke" not in call.names


async def test_a_hangup_from_core_ends_the_listening(settings):
    class Waiting(FakeVoice):
        async def listen(self, pcm_in, *, start_timeout, max_seconds):
            await asyncio.sleep(30)

    call = await Call(settings, voice=Waiting()).up()
    call.send({"say": "alert_calm", "listen": True})
    await call.until("spoke")
    call.send({"hangup": True})
    assert await call.finish(timeout=1) == "hangup_by_core"
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_a_goodbye_sent_behind_a_text_is_still_said(settings):
    call = await Call(settings).up()
    call.send({"speak": "Hello there."})
    call.send({"say": "goodbye"})
    call.send({"hangup": True})
    await call.finish()
    assert call.names[3:] == ["spoke", "spoke", "ended"]


# --- the owner calls Ahmad (--answer) ---


async def test_it_waits_and_picks_up_and_loads_the_voice_only_then(settings):
    call = Call(settings, voice=FakeVoice(["what time is it"]), answer=True).start()
    await call.until("ready")
    await asyncio.sleep(0.05)
    assert call.names == ["ready"] and call.voice.rendered == [] and call.phone.calls == []
    call.phone.owner_calls()
    await call.until("connected")
    assert call.names == ["ready", "incoming", "connected"]
    assert call.voice.rendered == ["hello"] and call.phone.calls == ["dial"]
    call.send({"say": "hello", "listen": True})
    await call.until("heard")
    call.phone.owner_hangs_up()
    assert await call.finish() == "owner_hung_up"
    assert call.phone.calls == ["dial", "hang_up", "close"]


async def test_waiting_has_no_time_limit_but_a_call_has(settings):
    clock = Clock()
    call = Call(settings, clock=clock, answer=True).start()
    await call.until("ready")
    clock.now += 10 * callproto.HARD_LIMIT_SECONDS
    await asyncio.sleep(0.05)
    assert not call.task.done()
    call.phone.owner_calls()
    await call.until("connected")
    clock.now += callproto.HARD_LIMIT_SECONDS
    assert await call.finish() == "max_time"


@pytest.mark.parametrize("who", ["owner", "core"])
async def test_a_call_given_up_while_the_voice_loads_is_never_picked_up(settings, who):
    loading = threading.Event()

    class Slow(FakeVoice):
        def render(self, key):
            loading.wait(5)
            return super().render(key)

    call = Call(settings, voice=Slow(), answer=True).start()
    await call.until("ready")
    call.phone.owner_calls()
    await call.until("incoming")
    if who == "owner":
        call.phone.owner_hangs_up()
    else:
        call.send({"hangup": True})
    assert await call.finish() == ("owner_hung_up" if who == "owner" else "hangup_by_core")
    loading.set()
    assert call.phone.calls == ["hang_up", "close"]  # core's no reaches the owner: it stops ringing


async def test_a_waiting_child_leaves_when_core_or_the_connection_is_gone(settings):
    call = Call(settings, answer=True).start()
    await call.until("ready")
    call.commands.put_nowait(None)
    await call.finish()
    assert call.phone.calls == ["close"] and call.ended()["reason"] == "internal_error"

    class Lost(FakePhone):
        async def incoming(self):
            raise CallFailed("internal_error")

    call = Call(settings, phone=Lost(), answer=True).start()
    assert await call.finish() == "internal_error"
    assert "incoming" not in call.names


def test_a_waiting_child_that_is_stuck_still_leaves_when_core_is_gone(tmp_path):
    proc, watchdog, _ = child(tmp_path, "answer", "--answer")
    try:
        read_until(proc, b'"ready"')
        time.sleep(1.2)  # well past the shortened hard limit
        assert proc.poll() is None
        time.sleep(2.5)  # and now it is stuck
        proc.stdin.close()
        assert proc.wait(timeout=30) == 4
    finally:
        watchdog.cancel()
        proc.kill()
        proc.stdout.close()
