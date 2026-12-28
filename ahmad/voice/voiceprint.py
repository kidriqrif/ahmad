"""Whose voice is this? WeSpeaker ResNet34 (CC BY 4.0), run on the laptop.

It learns from your first few hotkey turns and then answers only that voice, with the hotkey or on the mic
left open after a reply. It only filters: a voice that matches is still not a verified one, and a
recording of you passes.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ahmad.voice.audio import MIC_RATE

MODEL = "voxceleb_resnet34_LM.onnx"
PRINT = "owner.npy"  # your voice as 256 numbers; no audio is kept. Delete it and it is learnt afresh
PARTIAL = "owner-partial.npy"  # the same numbers, one row per turn, while still learning
MATCH = 0.35  # cosine. Same speaker is usually far above, another far below; scores are logged, to tune
SHORTEST = 1.0  # seconds of speech below which the open mic is not answered: a score means less
PADDING = 0.5  # the quiet Ears.capture leaves around the speech
LEARN = 6  # hotkey turns to learn from

_FRAME, _SHIFT, _FFT, _BINS = 400, 160, 512, 80  # 25 ms every 10 ms


def _mel(freq):
    return 1127.0 * np.log1p(freq / 700.0)


def _filters() -> np.ndarray:
    low, high = _mel(20.0), _mel(MIC_RATE / 2)
    edges = np.linspace(low, high, _BINS + 2)
    mel = _mel(np.arange(_FFT // 2) * MIC_RATE / _FFT)
    left, centre, right = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    return np.maximum(0.0, np.minimum((mel - left) / (centre - left), (right - mel) / (right - centre)))


_MELS = _filters().astype(np.float32)
_WINDOW = np.hamming(_FRAME).astype(np.float32)


def fbank(audio: np.ndarray) -> np.ndarray:
    """Frames by 80 log-mel energies, as the model was trained on (Kaldi's fbank, then the mean taken off)."""
    x = np.asarray(audio, np.float32) * 32768.0
    count = 1 + (len(x) - _FRAME) // _SHIFT
    frames = np.lib.stride_tricks.sliding_window_view(x, _FRAME)[::_SHIFT][:count].copy()
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 1.0 - 0.97
    power = np.abs(np.fft.rfft(frames * _WINDOW, _FFT)) ** 2
    logs = np.log(np.maximum(power[:, : _FFT // 2].astype(np.float32) @ _MELS.T, np.finfo(np.float32).eps))
    return logs - logs.mean(axis=0)


def unit(vector: np.ndarray) -> np.ndarray:
    return vector / np.linalg.norm(vector)


class Voiceprint:
    def __init__(self, folder: Path, log: Callable[[str], None]):
        self.folder, self.log = folder, log
        self.session = None
        # the clip last scored as the owner's. The clip and not a yes: an interrupted turn's check runs on,
        # and must not speak for the turn after it. Weak, so that no audio is kept
        self.matched: Callable[[], np.ndarray | None] = lambda: None

    def may_leave(self, audio: np.ndarray, verified: bool) -> bool:
        """Whether this turn, once checked, may leave the laptop. A check that broke lets the key through,
        but shows nothing about who spoke."""
        return self.matched() is audio if (self.folder / PRINT).exists() else verified

    def embed(self, audio: np.ndarray) -> np.ndarray:
        if self.session is None:
            import onnxruntime

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 2  # Whisper is transcribing the same clip on the other cores
            self.session = onnxruntime.InferenceSession(
                str(self.folder / MODEL), sess_options=options, providers=["CPUExecutionProvider"]
            )
        return unit(self.session.run(["embs"], {"feats": fbank(audio)[None].astype(np.float32)})[0][0])

    def __call__(self, audio: np.ndarray, verified: bool) -> bool:
        """Answer this turn? Once it has learnt you, only your voice. `verified`: the hotkey was pressed."""
        enrolled = (self.folder / PRINT).exists()
        long_enough = len(audio) >= (SHORTEST + PADDING) * MIC_RATE
        try:
            if not enrolled:
                if verified and long_enough:
                    self.learn(audio)
                return True
            # after a key press even a short clip is scored: "yes" is how you answer him
            if not long_enough and not verified:
                self.log("voice: too short to tell")
                return False
            score = float(self.embed(audio) @ np.load(self.folder / PRINT, allow_pickle=False))
            self.log(f"voice: {score:.2f} ({'key' if verified else 'open mic'})")
            if score >= MATCH:
                self.matched = weakref.ref(audio)
            return score >= MATCH
        except Exception as e:  # a missing or broken model must never stop the hotkey working
            self.log(f"voice check failed: {e!r}")
            return verified or not enrolled

    def learn(self, audio: np.ndarray) -> None:
        partial = self.folder / PARTIAL
        try:
            prints = [*np.load(partial, allow_pickle=False)] if partial.exists() else []
        except (ValueError, EOFError):  # cut short by a crash during a save: the save below replaces it
            self.log("voice: the half-learnt file is unreadable; learning again")
            prints = []
        prints.append(self.embed(audio))
        if len(prints) >= LEARN:
            scores = [float(p @ unit(sum(prints) - p)) for p in prints]  # each turn against the others
            # someone else who pressed the hotkey, or a noisy turn, scores low and is left out
            kept = [p for p, s in zip(prints, scores, strict=True) if s >= MATCH]
            if len(kept) >= LEARN - 1:
                whole = self.folder / f"new-{PRINT}"  # half a print would let anybody in
                np.save(whole, unit(sum(kept)).astype(np.float32), allow_pickle=False)
                whole.replace(self.folder / PRINT)
                partial.unlink(missing_ok=True)
                self.log("voice: learnt; only this voice is answered now")
                return
            del prints[int(np.argmin(scores))]  # too mixed to trust: drop the odd one out and go on
        np.save(partial, np.stack(prints), allow_pickle=False)
        self.log(f"voice: learning, {len(prints)} of {LEARN}")
