"""Voice frontend tests. Need the `voice` extra (the whole file is skipped without it); the round trip also
needs the Kokoro files in %LOCALAPPDATA%\\Ahmad\\voice. Nothing here touches a real mic or speaker."""

import asyncio
import io
import threading
import wave
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from ahmad.voice import audio, daemon, speech, wake  # noqa: E402
from ahmad.voice import cli as voice_cli  # noqa: E402
from ahmad.voice.audio import MIC_RATE, WavSink, read_wav, resample, write_wav  # noqa: E402
from ahmad.voice.speech import HINT, Ears, Groq  # noqa: E402
from ahmad.voice.voiceprint import PRINT, Voiceprint  # noqa: E402
from tests.conftest import until  # noqa: E402

VOICE_DIR = voice_cli.VOICE_DIR


async def chunks(audio, size=512):
    for i in range(0, len(audio) - size + 1, size):
        yield audio[i : i + size]


class FakeEars:
    """Hears each phrase in turn, then silence."""

    def __init__(self, *heard):
        self.heard = list(heard or ["what time is it"])
        self.timeouts, self.hints = [], []

    async def capture(self, source, start_timeout, end_silence):
        self.timeouts.append(start_timeout)
        await source.aclose()
        return np.zeros(1600, np.float32) if self.heard else None

    def transcribe(self, audio, hint=True):
        self.hints.append(hint)
        return self.heard.pop(0)


class FakeMouth:
    def __init__(self):
        self.said = []

    def speak(self, text):
        self.said.append(text)
        return np.full(240, 0.1, np.float32)


def still_playing():
    """A sink.done() that never finishes, and an event set once playback has reached it."""
    reached = asyncio.Event()

    async def done():
        reached.set()
        await asyncio.Event().wait()

    return done, reached


class FakeCore:
    def __init__(self, connected=True, hang=False):
        self.connected, self.hang, self.asked = connected, hang, []
        self.alerts = asyncio.Queue()

    async def dash(self):
        return None

    async def ask(self, text, verified=True):
        self.asked.append((text, verified))
        if self.hang:
            await asyncio.Event().wait()
        yield "It's noon. Nice and sunny."


def voice(ears=None, core=None):
    return daemon.Voice(
        ears or FakeEars(), FakeMouth(), WavSink(), core or FakeCore(), source=lambda: chunks([])
    )


async def test_silence_is_not_an_utterance():
    assert await Ears.capture(chunks(np.zeros(MIC_RATE * 3, np.float32)), start_timeout=1) is None


async def test_turn_then_unverified_follow_up():
    core = FakeCore()
    v = voice(ears=FakeEars("what time is it", "and the date"), core=core)
    await v.conversation()
    # heard without a key press, so the follow-up goes as unverified
    assert core.asked == [("what time is it", True), ("and the date", False)]
    assert v.ears.timeouts == [daemon.FIRST_WORDS, daemon.FOLLOW_UP, daemon.FOLLOW_UP]
    assert v.ears.hints == [True, False]  # the names hint makes Whisper hear words in a TV's babble


async def test_a_late_sentence_is_counted_as_a_break_in_the_speech():
    class SlowCore(FakeCore):
        async def ask(self, text, verified=True):
            yield "First."
            await asyncio.sleep(0.2)
            yield "Second."

    v = voice(core=SlowCore())
    await v.reply("hello", True)
    assert len(v.dry) == 1 and 0.15 < v.dry[0] < 1.0


async def test_a_long_reply_is_made_a_piece_at_a_time():
    class LongCore(FakeCore):
        async def ask(self, text, verified=True):
            yield (
                "You have a chart window, a mail inbox, an untitled note, "
                "the downloads folder and a music player."
            )

    v = voice(core=LongCore())
    await v.reply("hello", True)
    assert len(v.mouth.said) == 2


async def test_nothing_heard_plays_the_nothing_cue():
    v = voice(ears=FakeEars())
    v.ears.heard = []
    assert not await v.turn()
    assert len(v.sink.parts) == 2


async def test_core_down_says_so():
    v = voice(core=FakeCore(connected=False))
    await v.turn()
    assert len(v.sink.parts) == 3  # listen, heard, the can't-reach line


async def test_barge_in_cancels_the_current_turn():
    v = voice(core=FakeCore(hang=True))
    await v.interrupt_and(v.conversation())
    await asyncio.sleep(0.05)
    first = v.current
    await v.interrupt_and(v.announce("Reminder: stretch."))
    assert first.cancelled()
    await v.current


async def test_reminder_cut_off_by_the_hotkey_is_said_again_later():
    v = voice()
    v.sink.done, playing = still_playing()
    await v.interrupt_and(v.announce("Reminder: stretch."))
    await asyncio.wait_for(playing.wait(), 2)
    await v.interrupt_and(asyncio.Event().wait())  # the owner presses the hotkey mid-reminder
    assert v.core.alerts.get_nowait() == "Reminder: stretch."
    v.current.cancel()


async def test_stop_everything_drops_a_reminder_held_back():
    v = voice(ears=FakeEars("stop everything"))
    v.sink.done, playing = still_playing()  # the reminder is still playing
    alerts = asyncio.create_task(v.alerts())
    await v.core.alerts.put("Reminder: stretch.")
    await asyncio.wait_for(playing.wait(), 2)
    v.sink.done = WavSink().done
    await v.interrupt_and(v.turn())  # the owner presses the key mid-reminder and says stop everything
    await asyncio.wait({v.current})
    await v.core.alerts.put("Reminder: drink water.")  # queued behind stretch, if stretch had come back
    await until(lambda: "Reminder: drink water." in v.mouth.said)
    alerts.cancel()
    assert v.core.alerts.empty()
    assert v.mouth.said.count("Reminder: stretch.") == 1  # the reminder never came back
    assert v.core.asked == [("stop everything", True)]


async def test_reminder_never_cuts_off_a_turn_the_hotkey_just_started():
    v = voice()
    over = asyncio.create_task(asyncio.sleep(0))
    await over
    alerts = asyncio.create_task(v.alerts())
    async with v.switching:  # mid hotkey press: the old conversation is over, the new one not in yet
        v.current = over
        await v.core.alerts.put("Reminder: stretch.")
        await asyncio.sleep(0.3)
        new = v.current = asyncio.create_task(asyncio.Event().wait())
    await asyncio.sleep(0.3)
    assert not new.done() and not v.sink.parts  # the reminder waits for the conversation
    new.cancel()
    await asyncio.sleep(0.3)
    assert v.sink.parts  # then it plays
    alerts.cancel()
    await asyncio.gather(alerts, v.current, return_exceptions=True)


class StuckPlayer:
    """A playback device that takes the audio and keeps "playing" it."""

    made: list = []

    def __init__(self, rate):
        self.closed = False
        StuckPlayer.made.append(self)

    def write(self, pcm):
        pass

    def pending(self):
        return 1

    def close(self):
        self.closed = True


async def test_barge_in_stops_audio_still_playing():
    StuckPlayer.made.clear()
    sp = audio.Speaker(StuckPlayer)
    await sp.play(np.zeros(240, np.float32))
    waiting = asyncio.create_task(sp.done())
    await asyncio.sleep(0.05)
    assert not waiting.done()
    waiting.cancel()  # the hotkey's barge-in cancels the turn while done() waits...
    await asyncio.gather(waiting, return_exceptions=True)
    sp.stop()  # ...and then stops the speaker
    assert [p.closed for p in StuckPlayer.made] == [True]


@pytest.mark.parametrize("stop", [False, True], ids=["kept", "stop_everything"])
async def test_a_reminder_the_speaker_cannot_play_is_tried_again(monkeypatch, stop):
    monkeypatch.setattr(daemon, "SAY_AGAIN", 0.05)
    v = voice()

    async def no_device(samples):
        raise OSError("waveOutOpen failed")

    v.sink.play = no_device
    await v.announce("Reminder: stretch.")
    assert v.core.alerts.empty()  # not at once: that would be a busy loop
    if stop:
        v.halts += 1
    await asyncio.sleep(0.2)
    assert v.core.alerts.qsize() == (0 if stop else 1)


async def test_a_reminder_that_could_not_be_played_waits_while_core_is_halted(monkeypatch):
    monkeypatch.setattr(daemon, "SAY_AGAIN", 0.02)
    v, halted = voice(), [True]

    async def no_device(samples):
        raise OSError("waveOutOpen failed")

    async def dash():
        return {"core": {"halted": halted[0]}}

    v.sink.play, v.core.dash = no_device, dash
    await v.announce("Reminder: stretch.")
    await asyncio.sleep(0.15)
    assert v.core.alerts.empty()  # "stop everything" was typed in the window
    halted[0] = False
    await asyncio.sleep(0.15)
    assert v.core.alerts.qsize() == 1


async def test_a_speaker_that_never_finishes_is_an_error(monkeypatch):
    monkeypatch.setattr(audio, "PLAY_STALL", 0.05)
    StuckPlayer.made.clear()
    sp = audio.Speaker(StuckPlayer)
    await sp.play(np.zeros(240, np.float32))
    with pytest.raises(OSError, match="speaker"):
        async with asyncio.timeout(2):
            await sp.done()
    assert StuckPlayer.made[0].closed


async def test_the_mic_is_closed_when_the_turn_is_done(monkeypatch):
    opened = []

    class Mic:
        def __init__(self, rate, samples, buffers):
            self.closed = False
            opened.append(self)

        def read(self):
            return bytes(audio.CHUNK * 2)

        def close(self):
            self.closed = True

    monkeypatch.setattr(audio.winmm, "Recorder", Mic)
    source = audio.mic_source()
    assert len(await anext(source)) == audio.CHUNK and not opened[0].closed
    await source.aclose()
    assert opened[0].closed


async def test_a_mic_that_goes_quiet_is_an_error(monkeypatch):
    class Dead:
        def __init__(self, *a):
            pass

        def read(self):
            return None

        def close(self):
            pass

    monkeypatch.setattr(audio.winmm, "Recorder", Dead)
    monkeypatch.setattr(audio, "MIC_STALL", 0.05)
    with pytest.raises(OSError, match="microphone"):
        await anext(audio.mic_source())


@pytest.mark.parametrize(
    ("hint", "primed"), [(True, HINT), (False, None), ("Read my screen.", "Read my screen.")]
)
def test_whisper_is_primed_with_the_names_nothing_or_the_words_given(hint, primed):
    ears, seen = Ears.__new__(Ears), []
    ears.model = SimpleNamespace(transcribe=lambda _audio, **how: (seen.append(how), ([], None))[1])
    assert ears.transcribe(np.zeros(10, np.float32), hint) == ""
    assert seen[0]["initial_prompt"] == primed and seen[0]["temperature"] == [0.0, 0.4]


def test_one_word_over_and_over_is_noise_and_is_cut_short():
    ears, seen = Ears.__new__(Ears), []
    said = lambda text, ratio: SimpleNamespace(  # noqa: E731
        text=text, avg_logprob=-0.3, no_speech_prob=0.1, compression_ratio=ratio
    )
    segments = [said(" Read my screen.", 0.9), said(" No, no, no, no, no, no, no, no.", 10.8)]
    ears.model = SimpleNamespace(transcribe=lambda _audio, **how: (seen.append(how), (segments, None))[1])
    ears.phantoms = set()
    assert ears.transcribe(np.zeros(10, np.float32)) == "Read my screen."
    assert seen[0]["max_new_tokens"] == 200


# --- better hearing from Groq --------------------------------------------------------------------------

CLIP = np.zeros(1600, np.float32)


def segment(text, avg_logprob=-0.2, no_speech_prob=0.01, compression_ratio=1.1):
    return {
        "text": text,
        "avg_logprob": avg_logprob,
        "no_speech_prob": no_speech_prob,
        "compression_ratio": compression_ratio,
        "start": 0.0,
    }


def groq(answer, **kw):
    """A Groq whose server is `answer`, what it was sent, and what was logged."""
    sent, logged = [], []

    async def handle(request):
        sent.append(await request.aread())
        assert request.headers["authorization"] == "Bearer gsk_secret"
        return await answer() if callable(answer) else answer

    g = Groq("gsk_secret", log=logged.append, transport=httpx.MockTransport(handle), **kw)
    return g, sent, logged


def heard(*segments):
    return httpx.Response(200, json={"segments": list(segments)})


@pytest.mark.parametrize(
    ("hint", "primed"), [(True, HINT), (False, None), ("Open my notes.", "Open my notes.")]
)
async def test_groq_is_sent_a_wav_and_the_same_words_to_expect(hint, primed):
    g, sent, _ = groq(heard(segment(" Read my"), segment(" screen.")))
    assert await g(CLIP, hint) == "Read my screen."
    (body,) = sent
    with wave.open(io.BytesIO(body[body.index(b"RIFF") :])) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (MIC_RATE, 1, 2)
    assert (b'name="prompt"' in body) == (primed is not None) and (primed or "").encode() in body


@pytest.mark.parametrize(
    ("segments", "text"),
    [
        ([segment(" Thank you.")], ""),
        ([segment(HINT)], ""),  # as measured, out of hiss, a cough and clicks
        ([], ""),
        ([segment("Do it."), segment("Not.", avg_logprob=-1.4)], None),
        ([segment("No, no, no.", compression_ratio=9.0)], None),
        ([segment("Hello.", no_speech_prob=0.9, avg_logprob=-0.7)], None),
    ],
)
async def test_what_groq_may_have_made_up_is_not_used_and_pauses_nothing(segments, text):
    g, sent, logged = groq(heard(*segments))
    assert await g(CLIP) == text == await g(CLIP)
    assert len(sent) == 2 and logged == []


def limited(wait=None):
    return httpx.Response(429, headers={"retry-after": wait} if wait else {}, text="secret words")


async def _dead():
    raise httpx.ConnectError("secret words")


async def _hang():
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ("answer", "pause"),
    [
        (limited("7"), 7),
        (limited("999999"), 3600),
        (limited("soon"), 60),
        (limited(), 60),
        (httpx.Response(401, text="secret words"), 60),
        (httpx.Response(500), 60),
        (httpx.Response(200, text="secret words"), 60),
        (httpx.Response(200, json={"text": "secret words"}), 60),
        (_dead, 60),
        (_hang, 60),
    ],
)
async def test_groq_failing_is_left_alone_for_a_while(monkeypatch, answer, pause):
    monkeypatch.setattr(speech, "GROQ_SECONDS", 0.05)
    g, sent, logged = groq(answer)
    now = [1000.0]
    monkeypatch.setattr(speech, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert await g(CLIP) is None and await g(CLIP) is None and len(sent) == 1
    now[0] += pause - 0.5
    assert await g(CLIP) is None and len(sent) == 1
    now[0] += 1
    assert await g(CLIP) is None and len(sent) == 2
    assert len(logged) == 2 and "secret" not in str(logged)


def listening(*said, online="better", mine=True):
    v = daemon.Voice(FakeEars(*said), FakeMouth(), WavSink(), FakeCore(), source=lambda: chunks(CLIP))
    v.mine = lambda audio, verified: mine
    asked = []

    async def ask(audio, hint):
        asked.append(hint)
        if online is _hang:
            await _hang()
        return online

    v.online, v.may_leave = ask, lambda audio, verified: True
    return v, asked


@pytest.mark.parametrize(("online", "used"), [("better", "better"), (None, "wort time is it")])
async def test_what_groq_heard_replaces_what_the_laptop_heard(online, used):
    v, asked = listening("wort time is it", online=online)
    assert await v.turn() and v.core.asked == [(used, True)] and asked == [True]


async def test_a_turn_groq_heard_nothing_in_is_nothing():
    v, _ = listening("bzz bzz", online="")
    assert not await v.turn() and v.core.asked == []


@pytest.mark.parametrize(
    "said",
    [
        "stop everything",
        "no",
        "yes",
        "go ahead",
        "turn off the wake word",
        "undo that",
        "call me at 7",
        "remember that I like tea",
    ],
)
async def test_a_stop_a_yes_or_no_and_the_wake_words_switch_are_as_the_laptop_heard_them(said):
    v, asked = listening(said, online="yes")
    async with asyncio.timeout(5):
        await v.turn()
    assert asked == [] and all(text == said for text, _ in v.core.asked)


async def test_a_voice_that_is_not_the_owners_never_leaves_the_laptop():
    v, asked = listening("what time is it", mine=False)
    assert not await v.turn() and asked == []
    v, asked = listening("what time is it", "what time is it")
    v.may_leave = lambda audio, verified: verified
    assert await v.turn(verified=False) and asked == []
    assert await v.turn(verified=True) and asked == [True]


def test_only_a_voice_that_matched_may_leave_the_laptop(tmp_path):
    p = Voiceprint(tmp_path, lambda line: None)
    long = np.zeros(MIC_RATE * 2, np.float32)
    p.embed = lambda audio: np.array([1.0, 0.0])
    assert p(long, True) and p.may_leave(long, True) and not p.may_leave(long, False)  # not learnt yet
    np.save(tmp_path / PRINT, np.array([1.0, 0.0]))
    assert p(long, True) and p.may_leave(long, True) and p.may_leave(long, False)

    def broken(audio):
        raise OSError("no model")

    p.embed, after = broken, long.copy()
    assert p(after, True) and not p.may_leave(after, True)  # the key still works, on the laptop


async def test_the_check_of_an_interrupted_turn_does_not_speak_for_the_next_one(tmp_path):
    p = Voiceprint(tmp_path, lambda line: None)
    np.save(tmp_path / PRINT, np.array([1.0, 0.0]))
    first, second = (np.full(MIC_RATE * 2, x, np.float32) for x in (0.1, 0.2))
    started, go, ended = threading.Event(), threading.Event(), threading.Event()

    def embed(audio):
        if audio is second:
            raise OSError("no model")
        started.set()
        go.wait(5)
        return np.array([1.0, 0.0])

    def check(audio):
        p(audio, True)
        ended.set()

    p.embed = embed
    turn = asyncio.create_task(asyncio.to_thread(check, first))
    assert await asyncio.to_thread(started.wait, 5)
    turn.cancel()  # the thread runs on
    assert p(second, True)
    go.set()
    assert await asyncio.to_thread(ended.wait, 5)
    assert p.may_leave(first, True) and not p.may_leave(second, True)


@pytest.mark.parametrize(
    "online",
    [
        "go ahead",
        "yes",
        "no",
        "carry on",
        "turn on the wake word",
        "turn off the wake word",
        "just do messages",
        "undo that",
        "my name is Sam",
        "remember that I like tea",
        "read my emails",
        "draft replies to my emails",
        "what's on my calendar today",
        "remember for Laree that we launch in May",
        "forget everything about me",
        "call me every day at 8",
        "can you wake me up at 6",
    ],
)
async def test_what_loosens_counts_only_if_the_laptop_heard_it(online):
    v, _ = listening("what time is it", online=online)
    assert await v.turn() and v.core.asked == [("what time is it", True)]


async def test_a_stop_counts_from_groq_too():
    v, _ = listening("stop every thing", online="stop everything")
    await v.turn()
    assert v.halts == 1


@pytest.mark.parametrize(
    "said", ["how tall is mount everest, keep it local", "do it locally, what is my iban"]
)
async def test_what_must_stay_local_is_not_sent_to_groq(said):
    v, asked = listening(said, online="how tall is mount everest")
    assert await v.turn() and v.core.asked == [(said, True)] and asked == []


async def test_silence_is_not_sent():
    v, asked = listening("")
    assert not await v.turn() and asked == []


async def test_a_key_press_while_groq_listens_ends_the_wait():
    v, asked = listening("what time is it", online=_hang)
    turn = asyncio.create_task(v.turn())
    async with asyncio.timeout(5):
        await until(lambda: asked)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
    assert turn.cancelled() and v.core.asked == []
    g, sent, _ = groq(_hang)
    turn = asyncio.create_task(g(CLIP))
    await until(lambda: sent)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert g.paused_until == 0  # it did not fail


@pytest.mark.parametrize(("key", "on"), [("gsk_secret", True), (" ", False), (None, False)])
def test_groq_is_used_only_with_a_key_in_voice_env(monkeypatch, tmp_path, key, on):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_elsewhere")  # taking the line out must be enough
    monkeypatch.setattr(voice_cli, "SETTINGS", tmp_path / "voice.env")
    if key is not None:
        voice_cli.SETTINGS.write_text(f"GROQ_API_KEY={key}\n", "utf-8")
    v = SimpleNamespace(online=None)
    voice_cli._online(v)
    assert (v.online is not None) == on


@pytest.mark.skipif(not (VOICE_DIR / "voices-v1.0.bin").exists(), reason="Kokoro files not downloaded")
def test_speech_round_trip(tmp_path):
    from ahmad.voice.speech import Mouth

    said = Mouth(VOICE_DIR).speak("Remind me in ten minutes to check the rice.")
    pad = np.zeros(24000, np.float32)
    write_wav(tmp_path / "q.wav", np.concatenate([pad, said, pad]))
    audio, rate = read_wav(tmp_path / "q.wav")
    heard = asyncio.run(Ears.capture(chunks(resample(audio, rate, MIC_RATE))))
    text = Ears("base.en").transcribe(heard).lower()
    assert "ten minutes" in text or "10 minutes" in text, text


@pytest.mark.skipif(not (VOICE_DIR / "voices-v1.0.bin").exists(), reason="Kokoro files not downloaded")
def test_voice_blend():
    from ahmad.voice.speech import Mouth

    m = Mouth(VOICE_DIR, "hm_omega:3+am_onyx:1")
    k = m.kokoro
    want = (k.get_voice_style("hm_omega") * 3 + k.get_voice_style("am_onyx")) / 4
    assert np.allclose(m.voice, want) and m.lang == "en-us"
    assert Mouth(VOICE_DIR, "bm_george").lang == "en-gb"


@pytest.mark.skipif(not (VOICE_DIR / "voices-v1.0.bin").exists(), reason="Kokoro files not downloaded")
def test_speed_makes_the_same_sentence_shorter():
    from ahmad.voice.speech import Mouth

    line = "It is seven thirty in the evening."
    normal, fast = Mouth(VOICE_DIR).speak(line), Mouth(VOICE_DIR, speed=1.3).speak(line)
    assert len(fast) < len(normal) * 0.9


async def test_pressing_the_hotkey_starts_a_turn():
    v = voice()
    v.pressed()
    await until(lambda: v.current is not None)
    await v.current
    assert v.core.asked  # the turn ran and reached core


async def test_hotkey_mashing_leaves_one_conversation():
    v = voice()

    def forever():
        return asyncio.Event().wait()

    await asyncio.gather(*(v.interrupt_and(forever()) for _ in range(3)))
    await asyncio.sleep(0)
    live = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert live == [v.current]
    v.current.cancel()


async def test_a_follow_up_in_another_voice_closes_the_mic():
    core = FakeCore()
    v = voice(ears=FakeEars("what time is it", "buy this now", "and the date"), core=core)
    v.mine = lambda audio, verified: verified  # the follow-up is somebody else
    await v.conversation()
    assert core.asked == [("what time is it", True)]
    assert v.ears.timeouts == [daemon.FIRST_WORDS, daemon.FOLLOW_UP]  # and no further window


async def test_another_voice_with_the_key_is_told_no():
    core, heard = FakeCore(), []
    v = voice(ears=FakeEars("what's open", "and the date"), core=core)
    v.mine, v.on_heard = lambda audio, verified: False, heard.append
    await v.conversation()
    assert core.asked == [] and heard == []  # nothing of theirs reaches core or the screen
    assert v.mouth.said == [daemon.NOT_YOU]
    assert v.ears.timeouts == [daemon.FIRST_WORDS]  # and no follow-up window
    stopper = voice(ears=FakeEars("stop everything"), core=core)
    stopper.mine = v.mine
    await stopper.conversation()
    assert core.asked == [("stop everything", True)]


async def test_anyone_may_say_stop():
    core = FakeCore()
    v = voice(ears=FakeEars("what time is it", "stop everything"), core=core)
    v.mine = lambda audio, verified: verified
    await v.conversation()
    assert core.asked == [("what time is it", True), ("stop everything", False)]


class FakePrint(Voiceprint):
    """The model is replaced: a clip's first sample says which direction its voice points."""

    def __init__(self, folder):
        super().__init__(folder, lambda line: None)

    def embed(self, audio):
        v = np.zeros(8, np.float32)
        v[int(audio[0])] = 1.0
        return v


def clip(who, seconds=2.0):
    return np.full(int(seconds * MIC_RATE), who, np.float32)


def test_it_learns_the_voice_from_key_presses_and_then_tells_them_apart(tmp_path):
    check = FakePrint(tmp_path)
    assert check(clip(1), True) and check(clip(2), True)  # someone else borrows the key once
    assert check(clip(1, 0.4), True) and check(clip(2), False)  # too short; open mic: neither is learnt
    assert len(np.load(tmp_path / "owner-partial.npy")) == 2
    for _ in range(3):
        check(clip(1), True)
    assert check(clip(2), False), "not learnt yet: behaves as before"
    check(clip(1), True)
    assert (tmp_path / "owner.npy").exists() and not (tmp_path / "owner-partial.npy").exists()
    assert check(clip(1), False)
    assert not check(clip(2), False), "another voice on the open mic"
    assert not check(clip(1, 1.2), False), "too short to judge without the key"
    assert not check(clip(2), True), "another voice with the key"
    assert check(clip(1, 0.4), True), "your short yes is scored, not refused for being short"
    assert not check(clip(2, 0.4), True), "and someone else's short word is refused"


def test_a_voice_learnt_from_two_people_is_not_trusted(tmp_path):
    check = FakePrint(tmp_path)
    for who in (1, 2, 3, 4, 5, 6):
        check(clip(who), True)
    assert not (tmp_path / "owner.npy").exists()


@pytest.mark.parametrize("keep", [0, 0.5], ids=["empty", "cut_short"])
def test_a_half_written_partial_print_is_learnt_again(tmp_path, keep):
    check = FakePrint(tmp_path)
    check(clip(1), True)
    partial = tmp_path / "owner-partial.npy"
    data = partial.read_bytes()
    partial.write_bytes(data[: int(len(data) * keep)])
    for _ in range(6):
        check(clip(1), True)
    assert (tmp_path / "owner.npy").exists() and not partial.exists()


def test_a_broken_model_never_blocks_the_key(tmp_path):
    check = Voiceprint(tmp_path, lambda line: None)  # no model file in this folder
    assert check(clip(0.1), True) and check(clip(0.1), False), "not learnt: as before"
    np.save(tmp_path / "owner.npy", np.ones(256, np.float32) / 16)
    assert check(clip(0.1), True)
    assert not check(clip(0.1), False), "learnt, then broken: the open mic stays shut"


# the wake word


def detector(scores, calls=None):
    """A Detector on fakes: `scores` is what the classifier says to each 80 ms step after its priming."""
    steps = iter(scores)

    def mel(x):
        if calls is not None:
            calls.append(len(x))
        return np.zeros((8, 32), np.float32)

    d = wake.Detector(mel, lambda x: np.zeros((1, 96), np.float32), lambda x: next(steps, 0.0))
    return d


def test_the_word_is_heard_once_the_history_has_filled():
    d = detector([0.9] * 100)
    d.reset()
    quiet = np.zeros(wake.STEP, np.float32)
    assert [d.feed(quiet) for _ in range(wake.WARM + 1)] == [False] * wake.WARM + [True]


def test_a_low_score_is_never_the_word():
    d = detector([0.2] * 100)
    d.reset()
    assert not d.feed(np.zeros(wake.STEP * 20, np.float32))


def test_samples_are_taken_in_any_size_and_the_models_get_the_context(monkeypatch):
    calls = []
    d = detector([0.9] * 100, calls)
    d.reset()
    calls.clear()
    for _ in range(5):  # 5 x 512 = 2560 samples: two whole steps, with 512 left over
        d.feed(np.zeros(512, np.float32))
    assert calls == [wake.STEP + wake.CONTEXT] * 2
    d.reset()  # a reset forgets the left-over half step
    calls.clear()
    d.feed(np.zeros(wake.STEP - 512, np.float32))
    assert calls == []


def test_the_models_are_told_the_samples_at_16_bit_scale():
    seen = []
    d = wake.Detector(
        lambda x: seen.append(float(np.abs(x).max())) or np.zeros((8, 32), np.float32),
        lambda x: np.zeros((1, 96), np.float32),
        lambda x: 0.0,
    )
    seen.clear()
    d.feed(np.full(wake.STEP, 0.5, np.float32))
    assert seen == [16384.0]


def test_the_wake_files_must_all_be_there(tmp_path):
    assert not wake.ready(tmp_path)
    for name in wake.FILES:
        (tmp_path / name).write_bytes(b"x")
    assert wake.ready(tmp_path)


def woken(tmp_path, hits_on=3, ready=True, opened=None):
    """A Voice whose mic is endless silence and whose detector fires on the `hits_on`th chunk."""
    fed = []

    class Fake:
        def reset(self):
            fed.clear()

        def feed(self, chunk):
            fed.append(1)
            return len(fed) == hits_on

    async def mic():
        if opened is not None:
            opened.append("open")
        try:
            while True:
                yield np.zeros(audio.CHUNK, np.float32)
                await asyncio.sleep(0)
        finally:
            if opened is not None:
                opened.append("closed")

    v = daemon.Voice(FakeEars(), FakeMouth(), WavSink(), FakeCore(), source=mic)
    v.wake, v.wake_dir, v.wake_ready = Fake(), tmp_path, lambda: ready
    return v


async def test_the_wake_word_starts_a_turn_that_is_not_verified(tmp_path):
    v = woken(tmp_path)
    task = asyncio.create_task(v.listen_for_wake())
    await until(lambda: v.core.asked)
    task.cancel()
    # nobody pressed a key, so what is said can answer and remind but never act on the laptop
    assert v.core.asked == [("what time is it", False)]


async def test_the_mic_is_closed_before_the_turn_opens_its_own(tmp_path):
    opened = []
    v = woken(tmp_path, opened=opened)
    task = asyncio.create_task(v.listen_for_wake())
    await until(lambda: v.core.asked)
    task.cancel()
    assert opened[:2] == ["open", "closed"]


async def test_a_key_press_takes_the_mic_from_the_wake_loop(tmp_path):
    opened = []
    v = woken(tmp_path, hits_on=10**9, opened=opened)
    task = asyncio.create_task(v.listen_for_wake())
    await until(lambda: opened == ["open"])
    v.pressed()
    await until(lambda: "closed" in opened)
    await v.current
    task.cancel()
    assert v.core.asked and v.core.asked[0][1] is True  # the key press is the verified one


async def test_the_mic_stays_shut_until_the_voice_is_learnt(tmp_path):
    opened = []
    v = woken(tmp_path, ready=False, opened=opened)
    task = asyncio.create_task(v.listen_for_wake())
    await asyncio.sleep(0.1)
    task.cancel()
    assert opened == [] and v.core.asked == []


async def test_no_mic_means_a_quiet_retry_not_a_crash(tmp_path):
    v = woken(tmp_path)
    tries = []

    async def broken():
        tries.append(1)
        raise OSError("no recording device")
        yield  # pragma: no cover

    v.source = broken
    task = asyncio.create_task(v.listen_for_wake())
    await until(lambda: tries)
    await asyncio.sleep(0.05)
    assert not task.done() and len(tries) == 1  # waiting to try again, not dead
    task.cancel()


async def test_the_wake_word_can_be_turned_off_by_voice_and_on_only_with_the_key(tmp_path):
    v = woken(tmp_path)
    v.ears = FakeEars("turn off the wake word")
    assert await v.turn()
    assert not v.wake_on() and (tmp_path / daemon.WAKE_OFF).exists()
    assert v.core.asked == []  # answered here, never sent to core
    assert "stopped listening" in v.mouth.said[-1]
    v.ears = FakeEars("turn on the wake word")
    assert await v.turn(verified=False)
    assert not v.wake_on() and "Press the key" in v.mouth.said[-1]
    v.ears = FakeEars("turn on the wake word")
    assert await v.turn()
    assert v.wake_on() and v.core.asked == []


async def test_a_guest_may_turn_the_wake_word_off_but_not_on(tmp_path):
    asked = []
    v = woken(tmp_path)
    v.mine = lambda audio, verified: asked.append(verified) or False  # the speaker check: not the owner
    v.ears = FakeEars("turn off the wake word")
    assert await v.turn(verified=False)  # a guest on the open mic
    assert not v.wake_on() and (tmp_path / daemon.WAKE_OFF).exists()
    assert v.core.asked == [] and daemon.NOT_YOU not in v.mouth.said and asked == [False]
    v.ears = FakeEars("turn on the wake word")
    assert not await v.turn(verified=True)  # a guest with the key: dropped before wake_switch
    assert (tmp_path / daemon.WAKE_OFF).exists() and v.mouth.said[-1] == daemon.NOT_YOU
    v.ears = FakeEars("turn off the wake word and call dad")
    assert not await v.turn(verified=False)  # only the exact command passes the check
    assert v.core.asked == []


class ModelError(Exception):  # what onnxruntime raises: an Exception, but neither OSError nor RuntimeError
    pass


async def test_a_wake_detector_that_fails_is_a_quiet_retry_not_a_dead_daemon(tmp_path, capsys):
    v = woken(tmp_path)
    fed = []

    class Broken:
        def reset(self):
            pass

        def feed(self, chunk):
            fed.append(1)
            raise ModelError("score 0.97")

    v.wake = Broken()
    task = asyncio.create_task(v.listen_for_wake())
    await until(lambda: fed)
    await asyncio.sleep(0.05)
    assert not task.done() and len(fed) == 1  # waiting to try again, not dead
    err = capsys.readouterr().err
    assert "ModelError" in err and "0.97" not in err  # the class, never what the detector said
    task.cancel()
    with pytest.raises(asyncio.CancelledError):  # shutting down still works
        await task


def test_a_wake_model_that_will_not_load_leaves_the_key_working(tmp_path, monkeypatch):
    served = []

    async def serve(self, key):
        served.append((self.wake, self.wake_dir))

    def broken(folder):
        raise ModelError("InvalidProtobuf")

    monkeypatch.setattr(voice_cli, "SETTINGS", tmp_path / "voice.env")
    monkeypatch.setattr(voice_cli, "_models", lambda *a, **k: (FakeEars(), FakeMouth()))
    monkeypatch.setattr(wake, "ready", lambda folder: True)
    monkeypatch.setattr(wake, "load", broken)
    monkeypatch.setattr(daemon.Voice, "serve", serve)
    r = CliRunner().invoke(voice_cli.app, ["run", "--voice-dir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    assert served == [(None, None)]  # the daemon still serves, without the wake word
    assert "could not load (ModelError)" in r.output


async def test_the_wake_word_cannot_be_turned_on_when_it_is_not_installed(tmp_path):
    v = woken(tmp_path)
    v.wake = None
    v.ears = FakeEars("turn on the wake word")
    assert await v.turn()
    assert "isn't installed" in v.mouth.said[-1]


async def test_the_longest_utterance_is_counted_from_its_first_word(monkeypatch):
    def loud(audio, _options):
        at = np.flatnonzero(audio)
        return [{"start": int(at[0]), "end": int(at[-1]) + 1}] if len(at) else []

    monkeypatch.setattr(speech, "get_speech_timestamps", loud)

    async def thinking_then_talking(seconds):
        for level, tenths in ((0, 40), (1, seconds * 10), (0, 20)):
            for _ in range(tenths):
                yield np.full(MIC_RATE // 10, level, np.float32)

    kept = await Ears.capture(thinking_then_talking(5), start_timeout=5, max_seconds=6)
    assert np.count_nonzero(kept) == 5 * MIC_RATE  # the 4 quiet seconds do not eat into the 6
    cut = await Ears.capture(thinking_then_talking(9), start_timeout=5, max_seconds=6)
    assert 6 * MIC_RATE <= np.count_nonzero(cut) < 7 * MIC_RATE


async def test_an_answer_cut_off_by_core_going_away_is_said_to_be_cut_off():
    class DyingCore(FakeCore):
        async def ask(self, text, verified=True):
            yield "It's"
            raise ConnectionError("core went away")

    v, said = voice(core=DyingCore()), []
    speak = v.speak

    async def heard(text):
        said.append(text)
        return await speak(text)

    v.speak = heard
    await v.reply("hello", True)
    assert said == ["It's", daemon.CANT_REACH]


def test_only_the_owner_is_answered_and_the_open_mic_waits_until_his_voice_is_learnt(tmp_path, monkeypatch):
    served = []

    async def serve(self, key):
        served.append(self)

    monkeypatch.setattr(voice_cli, "SETTINGS", tmp_path / "voice.env")
    monkeypatch.setattr(voice_cli, "_models", lambda *a, **k: (FakeEars(), FakeMouth()))
    monkeypatch.setattr(wake, "ready", lambda folder: True)
    monkeypatch.setattr(wake, "load", lambda folder: object())
    monkeypatch.setattr(daemon.Voice, "serve", serve)
    r = CliRunner().invoke(voice_cli.app, ["run", "--voice-dir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    (v,) = served
    assert isinstance(v.mine, Voiceprint) and not v.wake_ready()
    (tmp_path / PRINT).touch()
    assert v.wake_ready()


def test_an_answer_starts_with_a_short_piece():
    chunks = daemon.chunks
    text = "Nothing is broken and every automatic job last succeeded, so there is nothing to do."
    first, *rest = chunks(text, soon=True)
    assert first == "Nothing is broken" and " ".join([first, *rest]) == text
    assert chunks("Yes, I can.", soon=True) == ["Yes, I can."]
    moon = "The moon is about 384 thousand kilometers away on average."
    assert chunks(moon, soon=True) == [moon]  # nowhere to breathe


async def test_core_learns_when_the_laptop_is_used_and_not_when_it_is_idle(monkeypatch):
    from ahmad.voice import client

    sent, core = [], client.CoreClient("none")
    # used; used again within the wait; long idle; nothing new; used
    looks = iter([(7, 30.0), (8, 1.0), (8, 900.0), (7, 40.0), (9, 6.0)])
    look = {}

    async def send(msg):
        sent.append(msg)

    async def soon(_):
        pass

    clock = iter([0, 5, 1000, 1005, 1010])
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def last_input():
        look["tick"], look["idle"] = next(looks)
        return look["tick"]

    monkeypatch.setattr(client.win32, "last_input", last_input)
    monkeypatch.setattr(client.win32, "idle", lambda: look["idle"])
    monkeypatch.setattr(core, "_send", send)
    monkeypatch.setattr(client.CoreClient, "connected", property(lambda _: len(sent) < 2))
    monkeypatch.setattr(client.asyncio, "sleep", soon)
    await core._tell_input()
    assert sent == [{"type": "input", "tick": 7}, {"type": "input", "tick": 9}]
