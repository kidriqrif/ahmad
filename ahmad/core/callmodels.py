"""The speech model files of two-way calls (spec/SPEC-calls.md, section 11): which four Whisper files there
are, the SHA-256 each must have, and how core copies them into its own folder. The owner-run step that first
copies them out of the owner's Hugging Face cache is `ahmad-setup.ps1 calls`, not code here.

Core cannot trust the shared folder, because the owner can write there. So it copies from the shared folder
into `s.models_dir`, checks the hash of every copy, and the call child loads only from that copy. Nothing here
ever downloads a model, and nothing here imports a speech library (numpy, faster-whisper, kokoro), so core
stays light. A failure carries a fixed text that names the file and nothing else: never the content of a file,
and never the text of an OS error (it can hold a path)."""

from __future__ import annotations

from pathlib import Path

from ahmad.core import studio
from ahmad.core.config import Settings

WHISPER_DIR = "faster-whisper-base.en"
# SHA-256 of the four files of Systran/faster-whisper-base.en (snapshot
# 3d3d5dee26484f91867d81cb899cfcf72b96be6c), computed on 2026-12-21 over the files in the owner's cache.
# tests/test_callmodels.py compares this table with the one in spec/SPEC-calls.md, section 11.2. Functions
# read it by name when they run, so a test can replace it. These are public SHA-256 digests of model files,
# not secrets: the gitleaks:allow marker on the tokenizer.json line keeps a secret scanner from flagging it.
WHISPER_FILES = {
    "config.json": "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",
    "model.bin": "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",
    "tokenizer.json": "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",  # gitleaks:allow
    "vocabulary.txt": "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
}


def _refused(name: str) -> str:
    return f"the speech model file {name} is missing or is not the expected one"


def files_present(folder: Path, files: dict[str, str]) -> bool:
    """Every file of the table is in the folder. Nothing is hashed."""
    return all((folder / name).is_file() for name in files)


def _copy(source: Path, target: Path, files: dict[str, str]) -> None:
    """studio.ensure_models, one file at a time, so that a failure can name the file. The copy goes to a
    `.part` file, is hashed, and replaces the target only when it matches."""
    for name, want in files.items():
        try:
            studio.ensure_models(source, target, {name: want})
        except studio.Failed:
            raise studio.Failed(_refused(name)) from None
        except OSError:  # its text can hold a path, so it is not repeated
            raise studio.Failed(f"the speech model file {name} could not be copied") from None


def prepare(s: Settings) -> None:
    """Blocking, run in a thread by core at start. Copies the two Kokoro files and the four Whisper files from
    their shared folders into core's own folder and checks each copy. Raises studio.Failed."""
    _copy(s.video_dir / "models", s.models_dir, studio.MODEL_FILES)
    _copy(s.calls_dir / "models" / WHISPER_DIR, s.models_dir / WHISPER_DIR, WHISPER_FILES)


def ready(s: Settings) -> bool:
    """All six files are in core's own folder. No hashing: prepare did that when it copied them."""
    return files_present(s.models_dir, studio.MODEL_FILES) and files_present(
        s.models_dir / WHISPER_DIR, WHISPER_FILES
    )
