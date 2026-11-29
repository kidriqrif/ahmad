"""Voice frontend tests. Need the `voice` extra (skipped in CI's core-only sync); the round trip also
needs the Kokoro files in ~/.local/share/ahmad/voice. Nothing here touches a real mic or speaker."""

import asyncio
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from ahmad.voice import daemon  # noqa: E402
from ahmad.voice.audio import MIC_RATE, WavSink, read_wav, resample, write_wav  # noqa: E402
from ahmad.voice.speech import Ears  # noqa: E402

VOICE_DIR = Path.home() / ".local/share/ahmad/voice"


async def chunks(audio, size=512):
    for i in range(0, len(audio) - size + 1, size):
        yield audio[i : i + size]


class FakeEars:
    """Hears each phrase in turn, then silence."""

    def __init__(self, *heard):
        self.heard = list(heard or ["what time is it"])
        self.timeouts = []

    async def capture(self, source, start_timeout, end_silence):
        self.timeouts.append(start_timeout)
        await source.aclose()
        return np.zeros(1600, np.float32) if self.heard else None

    def transcribe(self, audio):
        return self.heard.pop(0)


class FakeMouth:
    def speak(self, text):
        return np.full(240, 0.1, np.float32)


class FakeCore:
    def __init__(self, connected=True, hang=False):
        self.connected, self.hang, self.asked = connected, hang, []
        self.alerts = asyncio.Queue()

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


async def test_ping_answers_without_starting_a_turn(tmp_path):
    from ahmad.voice.client import trigger

    v = voice()
    path = tmp_path / "t.sock"
    async with await asyncio.start_unix_server(v.on_trigger_conn, path):
        assert await asyncio.to_thread(trigger, path, b"ping")
    assert v.current is None  # a second daemon checking for this one never opens its mic


async def test_hotkey_mashing_leaves_one_conversation():
    v = voice()

    def forever():
        return asyncio.Event().wait()

    await asyncio.gather(*(v.interrupt_and(forever()) for _ in range(3)))
    await asyncio.sleep(0)
    live = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert live == [v.current]
    v.current.cancel()
