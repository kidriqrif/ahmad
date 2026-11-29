"""Audio in and out. The mic is PipeWire's pw-record, open only during a turn; the speaker is pw-play.
WAV files stand in for both, so the whole pipeline can be tested without touching real devices."""

from __future__ import annotations

import asyncio
import contextlib
import os
import wave
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np

MIC_RATE = 16000  # what Whisper and Silero want
OUT_RATE = 24000  # what Kokoro makes
CHUNK = 512  # one Silero window at 16 kHz


def _target(var: str, monitor: bool = False) -> list[str]:
    """Default devices unless AHMAD_MIC_TARGET / AHMAD_SPEAKER_TARGET name a sink (tests use null sinks).
    The mic then records that sink's monitor; without stream.capture.sink PipeWire doesn't."""
    if not os.environ.get(var):
        return []
    return ["--target", os.environ[var]] + (["-P", "stream.capture.sink=true"] if monitor else [])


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


def write_wav(path: Path, samples: np.ndarray, rate: int = OUT_RATE) -> None:
    with wave.open(str(path), "wb") as w:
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
    """The default PipeWire source, open only while this generator runs."""
    p = await asyncio.create_subprocess_exec(
        "pw-record", "--raw", "--rate", str(MIC_RATE), "--channels", "1", "--format", "s16",
        *_target("AHMAD_MIC_TARGET", monitor=True), "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        while True:
            try:
                data = await p.stdout.readexactly(CHUNK * 2)
            except asyncio.IncompleteReadError:
                return
            yield from_pcm(data)
    finally:
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        await p.wait()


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
    """pw-play on the default sink. One process per reply, so stop() is an instant barge-in."""

    def __init__(self):
        self.p: asyncio.subprocess.Process | None = None

    async def play(self, samples: np.ndarray) -> None:
        if self.p is None or self.p.returncode is not None:
            self.p = await asyncio.create_subprocess_exec(
                "pw-play", "--raw", "--rate", str(OUT_RATE), "--channels", "1", "--format", "s16",
                *_target("AHMAD_SPEAKER_TARGET"), "-",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
        try:
            self.p.stdin.write(to_pcm(samples))
            await self.p.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            self.p = None

    async def done(self) -> None:
        """Wait until everything written so far has been heard."""
        p = self.p
        if p and p.returncode is None:
            p.stdin.close()
            await p.wait()  # self.p stays set meanwhile, so a barge-in's stop() can still kill it
        if self.p is p:
            self.p = None

    def stop(self) -> None:
        p, self.p = self.p, None
        if p and p.returncode is None:
            p.kill()
