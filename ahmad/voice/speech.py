"""Ears (Silero VAD endpointing + faster-whisper) and mouth (Kokoro). CPU only."""

from __future__ import annotations

import asyncio
import contextlib
import io
import time
from collections.abc import AsyncIterator, Callable, Set
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps

from ahmad.intents import normalise
from ahmad.voice.audio import MIC_RATE, write_wav

# whole transcripts Whisper invents from noise or silence
PHANTOMS = {"", "you", "thank you", "thanks for watching", "thank you for watching", "bye", "okay"}
VAD = VadOptions(threshold=0.5, min_speech_duration_ms=200, min_silence_duration_ms=300, speech_pad_ms=0)
# names Whisper otherwise mishears ("use cloth", "Amad"); in docs/benchmarks.md it cut WER from 6.1% to 2.6%
HINT = "Ahmad, Claude, NIM, Laree, Singapore."

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_SECONDS = 2.5  # for all of it: finding the address, sending, the answer
GROQ_PAUSE = 60.0  # after a failure, unless the answer names its own wait


def clear(s) -> bool:
    """Whether a segment is speech and not something Whisper made out of noise."""
    return (
        s.avg_logprob > -1.0
        and not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.5)
        and s.compression_ratio <= 2.4  # "No, no, no, no ..." out of noise; Whisper's own limit
    )


class Groq:
    """Whisper large on Groq's servers. None means: use what the laptop heard."""

    def __init__(
        self,
        key: str,
        phantoms: Set[str] = PHANTOMS,
        log: Callable[[str], None] = lambda line: None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.key, self.phantoms, self.log, self.transport = key, phantoms, log, transport
        self.paused_until = 0.0

    async def __call__(self, audio: np.ndarray, hint: bool | str = True) -> str | None:
        """hint: as for Ears.transcribe."""
        if time.monotonic() < self.paused_until:
            return None
        wav = io.BytesIO()
        write_wav(wav, audio, MIC_RATE)
        data = {"model": "whisper-large-v3-turbo", "language": "en", "response_format": "verbose_json"}
        if prompt := HINT if hint is True else hint:
            data["prompt"] = prompt
        wait = GROQ_PAUSE
        try:
            # httpx's own limit is for each step and leaves out a slow name lookup
            async with asyncio.timeout(GROQ_SECONDS), httpx.AsyncClient(transport=self.transport) as c:
                r = await c.post(
                    GROQ_URL,
                    data=data,
                    files={"file": ("a.wav", wav.getvalue(), "audio/wav")},
                    headers={"Authorization": f"Bearer {self.key}"},
                )
            if r.status_code == 429:
                with contextlib.suppress(ValueError):
                    wait = min(max(float(r.headers.get("retry-after", wait)), 1.0), 3600.0)
            r.raise_for_status()
            segments = [SimpleNamespace(**s) for s in r.json()["segments"]]
            if not all(map(clear, segments)):  # all or nothing: leaving one out could lose a "don't"
                return None
            text = " ".join(s.text.strip() for s in segments).strip()
        except Exception as e:  # it is optional: nothing here may end a turn
            self.paused_until = time.monotonic() + wait
            status = getattr(getattr(e, "response", None), "status_code", "")
            self.log(f"groq: {type(e).__name__} {status}; the laptop alone for {wait:.0f}s")
            return None
        # out of hiss or a cough it writes the words it was told to expect
        made_up = normalise(text) in self.phantoms or (prompt and normalise(text) == normalise(prompt))
        return "" if made_up else text


class Ears:
    phantoms = PHANTOMS  # a call hears "bye" too: ahmad/core/callaudio.py

    def __init__(self, model: str = "base.en", threads: int = 4):
        self.model = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)

    @staticmethod
    async def capture(
        chunks: AsyncIterator[np.ndarray],
        start_timeout: float = 5.0,
        end_silence: float = 0.8,
        max_seconds: float = 20.0,
    ) -> np.ndarray | None:
        """Read until the speaker stops, or has talked for max_seconds. None if nobody started talking within
        start_timeout."""
        try:
            return await Ears._capture(chunks, start_timeout, end_silence, max_seconds)
        finally:
            await chunks.aclose()  # closes the mic the moment the turn has what it needs

    @staticmethod
    async def _capture(chunks, start_timeout, end_silence, max_seconds) -> np.ndarray | None:
        buf: list[np.ndarray] = []
        n = checked = 0
        segs: list[dict] = []
        async for c in chunks:
            buf.append(c)
            n += len(c)
            if n - checked < MIC_RATE // 5:  # look again every 200 ms of audio
                continue
            checked = n
            segs = get_speech_timestamps(np.concatenate(buf), VAD)
            if not segs:
                if n > start_timeout * MIC_RATE:
                    return None
            elif (
                n - segs[-1]["end"] >= end_silence * MIC_RATE
                or n - segs[0]["start"] >= max_seconds * MIC_RATE
            ):
                break
        else:  # the source ran out (a file): whatever speech there was is the utterance
            segs = get_speech_timestamps(np.concatenate(buf), VAD) if buf else []
        if not segs:
            return None
        audio = np.concatenate(buf)
        pad = MIC_RATE // 4
        return audio[max(0, segs[0]["start"] - pad) : segs[-1]["end"] + pad]

    def transcribe(self, audio: np.ndarray, hint: bool | str = True) -> str:
        """hint: prime Whisper with the names, or with the text given (a call). The names are only for
        hotkey turns: on background babble they make Whisper write out sentences nobody said about twice as
        often."""
        segments, _ = self.model.transcribe(
            audio,
            language="en",
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt=HINT if hint is True else hint or None,
            temperature=[0.0, 0.4],  # by default it tries babble six times over, for 14 s
            max_new_tokens=200,  # for each 30 s, more than anyone says: it can repeat one word up to 448
        )
        text = " ".join(s.text.strip() for s in segments if clear(s)).strip()
        return "" if normalise(text) in self.phantoms else text


class Mouth:
    def __init__(
        self,
        model_dir: Path,
        voice: str = "am_michael",
        model: str = "kokoro-v1.0.int8.onnx",
        speed: float = 1.0,
    ):
        from kokoro_onnx import Kokoro

        self.speed = speed
        self.kokoro = Kokoro(str(model_dir / model), str(model_dir / "voices-v1.0.bin"))
        self.voice = self.style(voice)
        self.lang = "en-gb" if all(v.startswith("b") for v in voice.split("+")) else "en-us"

    def style(self, voice: str) -> str | np.ndarray:
        """A voice name, or a blend such as "hm_omega:0.6+am_onyx:0.4" (equal weights if left out)."""
        if "+" not in voice:
            return voice
        parts = [p.partition(":") for p in voice.split("+")]
        weights = [float(w) if w else 1.0 for _, _, w in parts]
        mix = sum(
            self.kokoro.get_voice_style(name) * w for (name, _, _), w in zip(parts, weights, strict=True)
        )
        return (mix / sum(weights)).astype(np.float32)

    def speak(self, text: str) -> np.ndarray:
        """24 kHz float32 samples."""
        samples, _rate = self.kokoro.create(text, voice=self.voice, lang=self.lang, speed=self.speed)
        return samples.astype(np.float32)
