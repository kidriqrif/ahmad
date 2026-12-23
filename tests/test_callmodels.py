"""The speech model files of two-way calls: the pinned table and the copy into core's own folder. Fake files
and temp folders only: no model, no network, nothing downloaded."""

import hashlib
import re
from pathlib import Path

import pytest

from ahmad.core import callmodels, studio

KOKORO = {"kokoro-v1.0.int8.onnx": b"pretend kokoro model", "voices-v1.0.bin": b"pretend voices"}
WHISPER = {
    "config.json": b'{"pretend": "config"}',
    "model.bin": b"pretend whisper weights",
    "tokenizer.json": b'{"pretend": "tokenizer"}',
    "vocabulary.txt": b"pretend\nvocabulary\n",
}
SPEC = Path(__file__).parents[1] / "spec" / "SPEC-calls.md"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(folder: Path, files: dict[str, bytes]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)


@pytest.fixture
def shared(settings, monkeypatch):
    """Fake shared folders in the places prepare() reads, and the two pinned tables replaced by the hashes of
    the fake files (the real tables are checked in their own tests)."""
    write(settings.video_dir / "models", KOKORO)
    write(settings.calls_dir / "models" / callmodels.WHISPER_DIR, WHISPER)
    monkeypatch.setattr(studio, "MODEL_FILES", {n: sha(d) for n, d in KOKORO.items()})
    monkeypatch.setattr(callmodels, "WHISPER_FILES", {n: sha(d) for n, d in WHISPER.items()})
    return settings


def own_whisper(s) -> Path:
    return s.models_dir / callmodels.WHISPER_DIR


def test_prepare_copies_and_verifies(shared):
    assert not callmodels.ready(shared)
    callmodels.prepare(shared)
    assert callmodels.ready(shared)
    for name, data in KOKORO.items():
        assert (shared.models_dir / name).read_bytes() == data
    for name, data in WHISPER.items():
        assert (own_whisper(shared) / name).read_bytes() == data
    # the shared folders can go: core keeps loading its own copy, and a second prepare changes nothing
    for folder in (shared.video_dir / "models", shared.calls_dir / "models" / callmodels.WHISPER_DIR):
        for f in folder.iterdir():
            f.unlink()
    callmodels.prepare(shared)
    assert callmodels.ready(shared)


@pytest.mark.parametrize("name", list(WHISPER))
def test_prepare_rejects_a_wrong_hash_and_leaves_no_file(shared, name):
    shared_file = shared.calls_dir / "models" / callmodels.WHISPER_DIR / name
    shared_file.write_bytes(b"CONTENT-MARKER not the pinned file")
    with pytest.raises(studio.Failed) as caught:
        callmodels.prepare(shared)
    assert name in str(caught.value) and "CONTENT-MARKER" not in str(
        caught.value
    )  # the file, never its content
    assert not (own_whisper(shared) / name).exists()  # the bad one left nothing behind
    assert not callmodels.ready(shared)


@pytest.mark.parametrize("name", [*KOKORO, *WHISPER])
def test_prepare_refuses_a_missing_file_and_names_it(shared, name):
    for folder in (shared.video_dir / "models", shared.calls_dir / "models" / callmodels.WHISPER_DIR):
        (folder / name).unlink(missing_ok=True)
    with pytest.raises(studio.Failed, match=re.escape(name)):
        callmodels.prepare(shared)


def test_prepare_replaces_a_tampered_copy_only_from_a_good_source(shared):
    callmodels.prepare(shared)
    (own_whisper(shared) / "model.bin").write_bytes(b"tampered")
    callmodels.prepare(shared)
    assert (own_whisper(shared) / "model.bin").read_bytes() == WHISPER["model.bin"]
    (own_whisper(shared) / "model.bin").write_bytes(b"tampered again")
    (shared.calls_dir / "models" / callmodels.WHISPER_DIR / "model.bin").write_bytes(b"bad source")
    with pytest.raises(studio.Failed):
        callmodels.prepare(shared)


def test_prepare_leaves_no_part_file(shared):
    callmodels.prepare(shared)
    assert not list(shared.models_dir.rglob("*.part"))
    (shared.calls_dir / "models" / callmodels.WHISPER_DIR / "model.bin").write_bytes(b"bad")
    (own_whisper(shared) / "model.bin").unlink()
    with pytest.raises(studio.Failed):
        callmodels.prepare(shared)
    assert not list(shared.models_dir.rglob("*.part"))


def test_an_os_error_becomes_a_fixed_failure_without_its_text(shared, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("C:\\Users\\someone\\PATH-MARKER is locked")

    monkeypatch.setattr(studio.shutil, "copyfile", boom)
    with pytest.raises(studio.Failed) as caught:
        callmodels.prepare(shared)
    assert "PATH-MARKER" not in str(caught.value) and "could not be copied" in str(caught.value)


@pytest.mark.parametrize("missing", [*KOKORO, *(f"{callmodels.WHISPER_DIR}/{n}" for n in WHISPER)])
def test_ready_false_when_any_file_missing(shared, missing):
    callmodels.prepare(shared)
    assert callmodels.ready(shared)
    (shared.models_dir / missing).unlink()
    assert not callmodels.ready(shared)


def test_whisper_table_has_the_four_files_with_64_hex_hashes():
    assert set(callmodels.WHISPER_FILES) == {"config.json", "model.bin", "tokenizer.json", "vocabulary.txt"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in callmodels.WHISPER_FILES.values())
    assert callmodels.WHISPER_DIR == "faster-whisper-base.en"


def test_whisper_table_is_the_one_in_the_spec():
    """A changed digit is still 64 hex characters, so the table is compared with section 11.2 of the spec."""
    rows = re.findall(r"^\| `([\w.]+)` \| \d+ \| `([0-9a-f]{64})` \|$", SPEC.read_text("utf-8"), re.MULTILINE)
    assert len(rows) == 4
    assert dict(rows) == callmodels.WHISPER_FILES
