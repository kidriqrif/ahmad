"""The wake word, "hey Jarvis", heard on the laptop. Three small ONNX files run on onnxruntime, which the
voice extra already brings in: a mel spectrogram, a speech embedding, and the "hey Jarvis" classifier.
The files and the way they are chained follow openWakeWord (Apache-2.0 code; the models are CC BY-NC-SA
4.0, which is fine for one person's own use and is why they are fetched at install time, never committed).

Audio goes through here and is dropped. Nothing is saved, and neither the audio nor a score is logged.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np

MELS, EMBED, WORD = "melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx"
FILES = (MELS, EMBED, WORD)
STEP = 1280  # 80 ms: the models' own stride
CONTEXT = 480  # the mel model also reads the 30 ms before each step
FRAMES = 76  # mel frames in one embedding
WORD_FRAMES = 16  # embeddings in one "was that the word" decision
MEL_KEEP, EMBED_KEEP = 970, 120  # about 10 s of history, no more
# shortcut: one fixed threshold (the library's default). A false trigger only plays the listen tone and times
# out, and the speaker check still has to pass; raise it if the tone fires too often.
THRESHOLD = 0.5
WARM = 5  # the first scores after a reset come from a half-empty history and are ignored

Mel = Callable[[np.ndarray], np.ndarray]  # samples -> frames by 32
Embed = Callable[[np.ndarray], np.ndarray]  # 76 by 32 -> 96 numbers
Word = Callable[[np.ndarray], float]  # 16 by 96 -> score from 0 to 1


class Detector:
    def __init__(self, mel: Mel, embed: Embed, word: Word, threshold: float = THRESHOLD):
        self.mel, self.embed, self.word, self.threshold = mel, embed, word, threshold
        self.specs = np.ones((FRAMES, 32), np.float32)
        self.feats = np.zeros((0, 96), np.float32)
        self.tail = np.zeros(CONTEXT, np.float32)
        self.pending = np.zeros(0, np.float32)
        self.warm = 0
        noise = np.random.default_rng(0).integers(-1000, 1000, 16000 * 4).astype(np.float32)
        for i in range(0, len(noise) - STEP + 1, STEP):  # the library starts from noise too, not from nothing
            self._step(noise[i : i + STEP])
        self.primed = (self.specs, self.feats, self.tail)
        self.reset()

    def reset(self) -> None:
        self.specs, self.feats, self.tail = (a.copy() for a in self.primed)
        self.pending = np.zeros(0, np.float32)
        self.warm = WARM

    def feed(self, samples: np.ndarray) -> bool:
        """16 kHz samples between -1 and 1, any number of them. True if the word was just said."""
        self.pending = np.concatenate((self.pending, samples.astype(np.float32) * 32768.0))
        hit = False
        while len(self.pending) >= STEP:
            chunk, self.pending = self.pending[:STEP], self.pending[STEP:]
            hit = self._step(chunk) or hit
        return hit

    def _step(self, chunk: np.ndarray) -> bool:
        audio = np.concatenate((self.tail, chunk))
        self.tail = audio[-CONTEXT:]
        self.specs = np.vstack((self.specs, self.mel(audio)))[-MEL_KEEP:]
        self.feats = np.vstack((self.feats, self.embed(self.specs[-FRAMES:])))[-EMBED_KEEP:]
        if len(self.feats) < WORD_FRAMES:
            return False
        score = self.word(self.feats[-WORD_FRAMES:])
        if self.warm:
            self.warm -= 1
            return False
        return score >= self.threshold


def ready(folder: Path) -> bool:
    return all((folder / name).is_file() for name in FILES)


def load(folder: Path, threshold: float = THRESHOLD) -> Detector:
    """The three files in `folder`, on the CPU, one thread each: the speech models need the other cores."""
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1

    def session(name: str):
        return onnxruntime.InferenceSession(
            str(folder / name), sess_options=options, providers=["CPUExecutionProvider"]
        )

    mel_s, embed_s, word_s = session(MELS), session(EMBED), session(WORD)
    word_in = word_s.get_inputs()[0].name

    def mel(x: np.ndarray) -> np.ndarray:
        out = mel_s.run(None, {"input": x[None].astype(np.float32)})[0]
        return np.squeeze(out).reshape(-1, 32) / 10 + 2  # the library's own correction

    def embed(x: np.ndarray) -> np.ndarray:
        return embed_s.run(None, {"input_1": x[None, :, :, None].astype(np.float32)})[0].reshape(1, 96)

    def word(x: np.ndarray) -> float:
        return float(word_s.run(None, {word_in: x[None].astype(np.float32)})[0].reshape(-1)[0])

    return Detector(mel, embed, word, threshold)
