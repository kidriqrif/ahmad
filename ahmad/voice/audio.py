"""Audio in and out, on the default Windows devices. The mic is open during a turn and while the wake word is
waited for. WAV files stand in for both, so the whole pipeline can be tested without touching real devices."""

from __future__ import annotations

import asyncio
import time
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO

import numpy as np

from ahmad.voice import winmm

MIC_RATE = 16000  # what Whisper and Silero want
OUT_RATE = 24000  # what Kokoro makes
CHUNK = 512  # one Silero window at 16 kHz
MIC_BUFFERS = 64  # about 2 s of slack, so nothing is lost while speech detection runs
MIC_STALL = 3.0  # seconds without a single buffer means the device has gone
PLAY_STALL = 5.0  # seconds past the expected end of playback that mean the same


def to_pcm(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()


def from_pcm(data: bytes) -> np.ndarray:
    return np.frombuffer(data, "<i2").astype(np.float32) / 32768


def resample(samples: np.ndarray, src: int, dst: int) -> np.ndarray:
    # shortcut: linear interpolation is fine for speech going into STT; not for music
    if src == dst:
        return samples
    n = round(len(samples) * dst / src)
    return np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples).astype(np.float32)


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: need 16-bit PCM")
        data = from_pcm(w.readframes(w.getnframes()))
        if w.getnchannels() > 1:
            data = data.reshape(-1, w.getnchannels()).mean(axis=1)
        return data, w.getframerate()


def write_wav(to: Path | BinaryIO, samples: np.ndarray, rate: int = OUT_RATE) -> None:
    with wave.open(str(to) if isinstance(to, Path) else to, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(to_pcm(samples))


def tone(*notes: tuple[float, float], volume: float = 0.2) -> np.ndarray:
    """Earcon from (hz, seconds) notes, with short fades so nothing clicks."""
    parts = []
    for hz, sec in notes:
        t = np.arange(int(OUT_RATE * sec)) / OUT_RATE
        x = np.sin(2 * np.pi * hz * t) * volume
        fade = min(len(x) // 4, int(OUT_RATE * 0.008))
        x[:fade] *= np.linspace(0, 1, fade)
        x[-fade:] *= np.linspace(1, 0, fade)
        parts.append(x)
    return np.concatenate(parts).astype(np.float32)


EARCONS = {
    "listen": tone((660, 0.07), (990, 0.09)),  # mic is open
    "follow": tone((990, 0.08), volume=0.1),  # mic open again for a follow-up, quieter
    "heard": tone((990, 0.06), (740, 0.08)),  # mic closed, thinking
    "nothing": tone((440, 0.12), volume=0.12),  # heard nothing usable
    "alert": tone((784, 0.1), (988, 0.1), (1175, 0.16)),  # a reminder is coming
}


async def wav_source(path: Path) -> AsyncIterator[np.ndarray]:
    """A WAV file as if it were the mic: 16 kHz chunks, then the source ends."""
    data, rate = read_wav(path)
    data = resample(data, rate, MIC_RATE)
    for i in range(0, len(data) - CHUNK + 1, CHUNK):
        yield data[i : i + CHUNK]
        if i % (CHUNK * 32) == 0:
            await asyncio.sleep(0)


async def mic_source() -> AsyncIterator[np.ndarray]:
    """The default recording device, open only while this generator runs."""
    mic = winmm.Recorder(MIC_RATE, CHUNK, MIC_BUFFERS)
    try:
        heard = time.monotonic()
        while True:
            if (data := mic.read()) is None:
                if time.monotonic() - heard > MIC_STALL:
                    raise OSError("the microphone stopped delivering audio")
                await asyncio.sleep(0.01)
                continue
            heard = time.monotonic()
            yield from_pcm(data)
    finally:
        mic.close()


class WavSink:
    """Collects everything Ahmad would have played, earcons included."""

    def __init__(self):
        self.parts: list[np.ndarray] = []

    async def play(self, samples: np.ndarray) -> None:
        self.parts.append(samples)

    async def done(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def save(self, path: Path) -> None:
        write_wav(path, np.concatenate(self.parts) if self.parts else np.zeros(0, np.float32))


class Speaker:
    """The default playback device. One device handle per reply, so stop() is an instant barge-in."""

    def __init__(self, player=winmm.Player):
        self.player = player
        self.p: winmm.Player | None = None
        self.play_end = 0.0  # when everything written so far should have been heard

    async def play(self, samples: np.ndarray) -> None:
        if not len(samples):
            return
        if self.p is None:
            self.p = self.player(OUT_RATE)
            self.play_end = 0.0
        self.play_end = max(time.monotonic(), self.play_end) + len(samples) / OUT_RATE
        self.p.write(to_pcm(samples))

    async def done(self) -> None:
        """Wait until everything written so far has been heard."""
        p = self.p
        while p is not None and self.p is p and p.pending():  # a barge-in's stop() ends the wait too
            if time.monotonic() > self.play_end + PLAY_STALL:
                self.stop()
                raise OSError("the speaker stopped playing audio")
            await asyncio.sleep(0.01)
        if self.p is p:
            self.stop()

    def stop(self) -> None:
        p, self.p = self.p, None
        if p is not None:
            p.close()
