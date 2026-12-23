"""Audio for the call child (spec/SPEC-calls.md, sections 5 and 12.1): Ahmad's mouth, Ahmad's ears, and the
resampling between Telegram's PCM and the models' rates. Only ahmad.core.callproc imports this.

The mouth says the fixed lines of calltext (render, by key) and free text from core (speak). The audio lives
in memory for the length of one call and is never written to disk. The ears turn one utterance into text and
hand it back to the caller. That text is the owner's private speech, and free text may be just as private:
neither is ever logged, printed, put in an exception or written anywhere, and this module has no logger on
purpose.

numpy, faster-whisper and kokoro-onnx are imported inside the functions that use them (through ahmad.voice,
whose Ears, Mouth and PCM helpers this reuses), so importing this module costs nothing and works when the
`calls` extra is not installed."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path

from ahmad.core import calltext
from ahmad.core.callmodels import WHISPER_DIR
from ahmad.core.callproto import MAX_HEARD_CHARS

END_SILENCE_SECONDS = 0.8  # an utterance ends after this much silence (spec section 3, step 8)


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Signed 16 bit little endian mono PCM from `src` to `dst` hertz: the fallback of spec section 5 when
    ntgcalls does not honour the rates asked for (48 kHz to 16 kHz, 24 kHz to 48 kHz). A stray odd byte at the
    end is dropped."""
    pcm = pcm[: len(pcm) // 2 * 2]
    if src == dst or not pcm:
        return pcm
    from ahmad.voice import audio

    # shortcut: linear interpolation without a low-pass filter; fine for speech going into Whisper. Upgrade to
    # a proper filter if the fallback is ever used and recognition is poor
    return audio.to_pcm(audio.resample(audio.from_pcm(pcm), src, dst))


def drain(pcm_in: asyncio.Queue[bytes]) -> int:
    """Throw away everything that is queued. Returns how many items were dropped."""
    dropped = 0
    while not pcm_in.empty():
        pcm_in.get_nowait()
        dropped += 1
    return dropped


async def _frames(pcm_in: asyncio.Queue[bytes], start_timeout: float, max_seconds: float) -> AsyncIterator:
    """The queue as float32 chunks of 16 kHz audio, which is what Ears.capture reads. It is an async generator
    because capture closes it. Ears counts time in samples, so it would wait for ever when the frames stop (a
    lost connection): this ends the stream after `start_timeout` without a frame, and in any case after
    `start_timeout + max_seconds`, and capture then takes what it has."""
    from ahmad.voice.audio import from_pcm

    end = time.monotonic() + start_timeout + max_seconds
    spare = b""  # the first byte of a sample that arrived split across two frames
    while (wait := min(end - time.monotonic(), start_timeout)) > 0:
        try:
            data = spare + await asyncio.wait_for(pcm_in.get(), wait)
        except TimeoutError:
            return
        whole = len(data) // 2 * 2
        data, spare = data[:whole], data[whole:]
        if data:
            yield from_pcm(data)


class Voice:
    """Ahmad's mouth (Kokoro) and ears (Silero voice detector and Whisper base.en), loaded from core's own
    copy of the model files."""

    def __init__(self, models: Path, voice: str) -> None:
        """Loads both models: blocking, so the child runs it in a thread while the phone is not yet ringing.
        `models` is core's models folder. Whisper is given the folder of its files, never its name: a name
        makes faster-whisper look in the Hugging Face cache, and it may load only what core copied."""
        from ahmad.voice.speech import PHANTOMS, Ears, Mouth

        self._mouth = Mouth(models, voice)
        # it logs the phonemes of what is said at DEBUG; set here because its import sets the level itself
        logging.getLogger("kokoro_onnx").setLevel(logging.CRITICAL)
        self._ears = Ears(str(models / WHISPER_DIR))
        # "bye" ends a call. "okay" stays a phantom: Whisper also makes it out of noise, and here it would
        # approve what was just asked
        self._ears.phantoms = PHANTOMS - {"bye"}
        self._cache: dict[str, bytes] = {}
        self._lock = threading.Lock()  # one render at a time: the phonemizer under Kokoro is not thread safe

    def render(self, key: str) -> bytes:
        """The line for a key (a key of calltext.LINES, else KeyError) as 24 kHz signed 16 bit little endian
        mono PCM. Rendered once and cached for the life of this object, so a repeated line costs nothing."""
        words = calltext.line(key)
        with self._lock:
            if key not in self._cache:
                self._cache[key] = self._synthesize(words)
            return self._cache[key]

    def speak(self, text: str) -> bytes:
        """Free text as the same PCM. Never cached: it is private, and it is said once."""
        with self._lock:
            return self._synthesize(text)

    def _synthesize(self, words: str) -> bytes:
        from ahmad.voice.audio import to_pcm

        pcm = to_pcm(self._mouth.speak(words))
        if not pcm:
            raise RuntimeError("the voice made no audio")
        return pcm

    async def listen(
        self, pcm_in: asyncio.Queue[bytes], *, start_timeout: float, max_seconds: float
    ) -> str | None:
        """Listen for one utterance in 16 kHz signed 16 bit little endian mono PCM taken from the queue. None
        means nobody spoke within `start_timeout`; "" means speech that was a phantom or empty. The text is
        cut to MAX_HEARD_CHARS so that it always fits in one protocol line.

        Whatever is already queued is dropped first: it arrived while Ahmad was speaking or settling, so it
        may be Ahmad's own voice. Waiting SETTLE_SECONDS after speaking is up to the caller."""
        drain(pcm_in)
        audio = await self._ears.capture(
            _frames(pcm_in, start_timeout, max_seconds),
            start_timeout=start_timeout,
            end_silence=END_SILENCE_SECONDS,
            max_seconds=max_seconds,
        )
        if audio is None:
            return None
        text = await asyncio.to_thread(self._ears.transcribe, audio, False)  # hint=False, as for a voice turn
        return text[:MAX_HEARD_CHARS]
