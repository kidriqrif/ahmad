"""Turns one Telegram voice note into text, in a child process that core starts for that note and that ends
with it (ahmad.texting). The audio comes on stdin, one JSON line goes out on stdout, and nothing touches the
disk. The words are the owner's private speech: they are never logged.

The speech libraries are imported inside `hear`, so core can read the limits here without loading them."""

from __future__ import annotations

import io
import itertools
import json
import sys
from pathlib import Path

MAX_SECONDS = 120
MAX_BYTES = 5 * 1024 * 1024
RATE = 16000  # what Whisper takes


def _decode(data: bytes):
    """Mono float32 audio at RATE, or None when it runs past the limit. Not faster_whisper.decode_audio: in
    1.2.1 it passes av.open an argument that the locked av 19 no longer takes."""
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    parts, samples = [], 0
    with av.open(io.BytesIO(data)) as container:
        # lazy, so that a long note is given up on early; the last None empties the resampler
        for frame in itertools.chain(container.decode(audio=0), [None]):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray()[0])
                samples += out.samples
            if samples > (MAX_SECONDS + 1) * RATE:  # Telegram rounds a note's length to whole seconds
                return None
    return np.concatenate(parts).astype(np.float32) / 32768.0 if parts else np.zeros(0, np.float32)


def hear(folder: Path, data: bytes) -> dict:
    """{"text": ...} ("" when nothing was understood), or {"error": "setup" | "long"}. `folder` is core's own
    checked copy of the Whisper files."""
    try:
        import av

        from ahmad.core.callaudio import LIKELY
        from ahmad.voice.speech import Ears
    except ImportError:  # the extra is not installed
        return {"error": "setup"}
    try:
        audio = _decode(data)
    except (av.FFmpegError, IndexError, ValueError):  # not audio, or no sound in it
        return {"text": ""}
    if audio is None:
        return {"error": "long"}
    if not len(audio):
        return {"text": ""}
    return {"text": Ears(str(folder)).transcribe(audio, LIKELY)}


if __name__ == "__main__":
    print(json.dumps(hear(Path(sys.argv[1]), sys.stdin.buffer.read())))
