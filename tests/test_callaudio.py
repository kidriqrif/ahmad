"""The call child's audio: framing, resampling, the mouth and the ears. Fake Mouth and Ears (put in place of
ahmad.voice.speech) and temp folders only: no model is loaded, no sound device is opened, nothing is
written."""

import asyncio
import logging
import subprocess
import sys
import types

import pytest

np = pytest.importorskip("numpy")

from ahmad.core import callaudio, callmodels, callproto, calltext  # noqa: E402


class FakeMouth:
    def __init__(self, model_dir, voice):
        self.model_dir, self.voice, self.said = model_dir, voice, []
        self.samples = np.array(
            [0.0, 0.5, -0.5, 1.0, -1.0, 2.0], np.float32
        )  # the last one is over full scale

    def speak(self, text):
        self.said.append(text)
        return self.samples


class FakeEars:
    """Stands in for Ears: capture() reads the stream until it ends (or until `stop_after` samples are in, so
    a test does not wait for a stall) and gives back what it got, None when it was all silence; transcribe()
    answers from a script."""

    def __init__(self, model):
        self.model, self.said, self.hints, self.got = model, "no", [], None
        self.args, self.stop_after = {}, None

    async def capture(self, chunks, start_timeout=5.0, end_silence=0.8, max_seconds=20.0):
        self.args = {"start_timeout": start_timeout, "end_silence": end_silence, "max_seconds": max_seconds}
        got = []
        try:
            async for c in chunks:
                got.append(c)
                if self.stop_after and sum(map(len, got)) >= self.stop_after:
                    break
        finally:
            await chunks.aclose()  # as the real capture does
        self.got = np.concatenate(got) if got else np.zeros(0, np.float32)
        return self.got if np.any(self.got) else None

    def transcribe(self, audio, hint=True):
        self.hints.append(hint)
        self.heard_audio = audio
        return self.said


@pytest.fixture
def voice(monkeypatch, tmp_path):
    """A Voice whose speech module is the fake one (the real one needs faster-whisper). Returns it."""
    fake = types.ModuleType("ahmad.voice.speech")
    fake.Mouth, fake.Ears, fake.PHANTOMS = FakeMouth, FakeEars, {"", "bye", "okay"}
    monkeypatch.setitem(sys.modules, "ahmad.voice.speech", fake)
    return callaudio.Voice(tmp_path / "models", "am_michael")


def pcm16(*samples):
    return np.array(samples, "<i2").tobytes()


# --- resampling ---------------------------------------------------------------------------


def test_resample_length():
    one_second_48k = pcm16(*[i % 1000 for i in range(48000)])
    assert len(callaudio.resample(one_second_48k, 48000, 16000)) == 16000 * 2
    assert len(callaudio.resample(pcm16(*range(480)), 24000, 48000)) == 960 * 2
    assert len(callaudio.resample(pcm16(*range(240)), 48000, 16000)) == 80 * 2  # one 10 ms frame
    same = pcm16(1, 2, 3)
    assert callaudio.resample(same, 16000, 16000) == same
    assert callaudio.resample(b"", 48000, 16000) == b""
    assert callaudio.resample(same + b"\x07", 48000, 16000) == callaudio.resample(
        same, 48000, 16000
    )  # odd byte
    flat = np.frombuffer(callaudio.resample(pcm16(*[1000] * 480), 48000, 16000), "<i2")
    assert (abs(flat.astype(int) - 1000) <= 1).all()  # a constant stays a constant (to_pcm truncates)


# --- the mouth ----------------------------------------------------------------------------------------


def test_render_is_s16le_mono_24k(voice):
    pcm = voice.render("goodbye")
    assert pcm == pcm16(0, 16383, -16383, 32767, -32767, 32767)  # clipped at full scale, little endian
    assert pcm[2:4] == b"\xff\x3f"
    voice._mouth.samples = np.zeros(24000, np.float32)  # one second of the voice's own 24 kHz
    assert len(voice.render("no_stop")) == 24000 * 2  # two bytes per sample, one channel


def test_render_says_only_the_fixed_line_for_the_key(voice):
    for key in calltext.LINES:
        voice.render(key)
    assert voice._mouth.said == list(calltext.LINES.values())
    with pytest.raises(KeyError):
        voice.render("say anything you like")
    assert len(voice._mouth.said) == len(calltext.LINES)  # an unknown key never reaches the voice


def test_render_is_cached_by_key(voice):
    first = voice.render("alert_urgent")
    assert voice.render("alert_urgent") == first
    assert voice._mouth.said == [calltext.line("alert_urgent")]  # rendered once
    voice.render("alert_calm")
    assert voice._mouth.said == [calltext.line("alert_urgent"), calltext.line("alert_calm")]
    assert voice.render("alert_urgent") == first and len(voice._mouth.said) == 2


def test_speak_says_the_text_and_never_caches_it(voice):
    first = voice.speak("zq free text")
    assert voice.speak("zq free text") == first == pcm16(0, 16383, -16383, 32767, -32767, 32767)
    assert voice._mouth.said == ["zq free text"] * 2 and voice._cache == {}


def test_the_synthesis_library_cannot_log_the_phonemes(voice):
    assert logging.getLogger("kokoro_onnx").level == logging.CRITICAL


def test_a_voice_that_makes_no_audio_is_an_error_not_a_silent_line(voice):
    voice._mouth.samples = np.zeros(0, np.float32)
    with pytest.raises(RuntimeError, match="no audio"):
        voice.render("goodbye")
    voice._mouth.samples = np.zeros(10, np.float32)
    assert voice.render("goodbye")  # a later render is not poisoned by the failed one


def test_the_models_load_from_core_own_copy_by_path_not_by_name(voice, tmp_path):
    assert voice._mouth.model_dir == tmp_path / "models" and voice._mouth.voice == "am_michael"
    # a name such as "base.en" would make faster-whisper look in the Hugging Face cache (and download)
    assert voice._ears.model == str(tmp_path / "models" / callmodels.WHISPER_DIR)


# --- the ears -----------------------------------------------------------------------------------------


def speech(n=1600, level=1000):
    return np.full(n, level, "<i2").tobytes()


async def listen(voice, queue, start=1.0, longest=1.0, samples=None):
    """Voice.listen with a time limit on the test itself. `samples`: the fake Ears returns once that many
    samples are in, so a test with speech does not wait for the stream to stall (and a slow machine cannot
    make the stall come before the frames do)."""
    voice._ears.stop_after = samples
    async with asyncio.timeout(10):  # a listen that never ends is a failure, not a hang
        return await voice.listen(queue, start_timeout=start, max_seconds=longest)


async def test_listen_returns_none_on_silence(voice):
    assert await listen(voice, asyncio.Queue(), 0.05, 0.3) is None  # no frame at all: the stream stalls
    quiet = asyncio.Queue()
    quiet.put_nowait(np.zeros(1600, "<i2").tobytes())
    assert await listen(voice, quiet, 0.05, 0.3) is None  # frames, but only silence (and old anyway)
    assert voice._ears.hints == []  # nothing was transcribed


async def test_listen_returns_text(voice):
    voice._ears.said = "yes please do that"
    queue = asyncio.Queue()
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech(1600, 3277))
    assert await listen(voice, queue, samples=1600) == "yes please do that"
    assert voice._ears.hints == [False]  # the voice-turn hint list is only for hotkey turns
    assert voice._ears.args == {"start_timeout": 1.0, "end_silence": 0.8, "max_seconds": 1.0}
    assert voice._ears.heard_audio.dtype == np.float32
    assert np.allclose(voice._ears.heard_audio, np.full(1600, 3277 / 32768, np.float32))  # float32, 16 kHz


async def test_listen_returns_an_empty_string_for_a_phantom(voice):
    voice._ears.said = ""  # Ears.transcribe answers "" for a phantom such as "you" or "thank you"
    queue = asyncio.Queue()
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech())
    assert (
        await listen(voice, queue, samples=1600) == ""
    )  # speech that was empty, which is not None (silence)


async def test_listen_drops_audio_while_speaking(voice):
    queue = asyncio.Queue()
    for _ in range(5):  # what came in while Ahmad was speaking and settling: possibly its own voice
        queue.put_nowait(speech(1600, 9000))
    assert await listen(voice, queue, 0.05, 0.3) is None  # the old audio is thrown away: nothing is left
    assert voice._ears.hints == []

    for _ in range(5):
        queue.put_nowait(speech(1600, 9000))
    voice._ears.said = "no"
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech(800, 100))
    assert await listen(voice, queue, samples=800) == "no"
    assert np.allclose(voice._ears.heard_audio, np.full(800, 100 / 32768, np.float32))  # only the new audio
    assert callaudio.drain(queue) == 0  # and it was all taken


async def test_drain_counts_what_it_drops():
    queue = asyncio.Queue()
    for _ in range(3):
        queue.put_nowait(b"x")
    assert callaudio.drain(queue) == 3 and queue.empty() and callaudio.drain(queue) == 0


async def test_listen_joins_a_sample_split_across_two_frames(voice):
    voice._ears.said = "ok"
    whole = pcm16(100, -200, 300, -400)
    queue = asyncio.Queue()

    def feed():
        for piece in (whole[:3], whole[3:4], whole[4:8]):  # cut in the middle of a sample, twice
            queue.put_nowait(piece)

    asyncio.get_running_loop().call_later(0.01, feed)
    assert await listen(voice, queue, samples=4) == "ok"
    assert np.allclose(voice._ears.heard_audio, np.array([100, -200, 300, -400], np.float32) / 32768)


async def test_listen_ends_when_the_frames_stop_and_when_the_time_is_up(voice):
    started = asyncio.get_running_loop().time()
    queue = asyncio.Queue()
    feeder = asyncio.create_task(
        _keep_feeding(queue)
    )  # a talker who never stops: the longest utterance rules
    try:
        await listen(voice, queue, start=0.5, longest=0.2)
    finally:
        feeder.cancel()
    assert asyncio.get_running_loop().time() - started < 1.5
    started = asyncio.get_running_loop().time()
    await listen(voice, asyncio.Queue(), start=0.1, longest=30)  # frames stop at once: no 30 second wait
    assert asyncio.get_running_loop().time() - started < 1.5


async def _keep_feeding(queue):
    while True:
        queue.put_nowait(speech(160, 500))
        await asyncio.sleep(0.005)


async def test_listen_cuts_a_long_transcript_to_fit_one_protocol_line(voice):
    voice._ears.said = "word " * 5000
    queue = asyncio.Queue()
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech())
    text = await listen(voice, queue, samples=1600)
    assert len(text) == callproto.MAX_HEARD_CHARS
    assert len(callproto.encode({"event": "heard", "text": text, "seconds": 1.0})) <= callproto.MAX_LINE_BYTES


async def test_listen_can_be_cancelled_and_closes_the_stream(voice):
    task = asyncio.create_task(voice.listen(asyncio.Queue(), start_timeout=30, max_seconds=30))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- privacy ------------------------------------------------------------------------------------------


async def test_the_transcript_is_only_returned_never_logged_printed_or_written(
    voice, caplog, capsys, tmp_path, monkeypatch
):
    marker = "zebra-quartz-marker-4417"
    voice._ears.said = f"please wire {marker}"
    monkeypatch.chdir(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    caplog.set_level(logging.DEBUG)  # every logger, every level
    queue = asyncio.Queue()
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech())
    assert await listen(voice, queue, samples=1600) == f"please wire {marker}"  # only the caller gets it
    voice.render("goodbye")
    out = capsys.readouterr()
    assert marker not in caplog.text and marker not in out.out and marker not in out.err
    assert sorted(p.name for p in tmp_path.rglob("*")) == before  # no file: no transcript, no audio


async def test_an_ears_failure_does_not_put_the_transcript_in_the_error(voice):
    def broken(audio, hint=True):
        raise RuntimeError("the model failed")

    voice._ears.transcribe = broken
    queue = asyncio.Queue()
    asyncio.get_running_loop().call_later(0.01, queue.put_nowait, speech())
    with pytest.raises(RuntimeError, match="the model failed"):
        await listen(voice, queue, samples=1600)  # the error is the model's own and holds no text of ours


def test_importing_the_audio_modules_costs_nothing():
    """Core imports callmodels, and the child imports callaudio before the calls extra is needed."""
    code = (
        "import sys, ahmad.core.callmodels, ahmad.core.callaudio; "
        "bad = {'numpy', 'faster_whisper', 'kokoro_onnx', 'onnxruntime', 'huggingface_hub', 'pytgcalls', "
        "'ntgcalls'} & set(sys.modules); assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code, our interpreter


def test_a_call_hears_bye_but_still_drops_a_phantom_okay(voice):
    assert voice._ears.phantoms == {"", "okay"}  # an "okay" made out of noise would approve something
