"""Runs `python -I -m ahmad.core.importenv`, the way `ops\ahmad-setup.ps1 import-env` runs it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ahmad.core import win32


def run(env_file: Path, stdin: str | bytes) -> subprocess.CompletedProcess:
    env = {**os.environ, "USERPROFILE": str(env_file.parent.parent)}  # the profile ahmad.env lives in
    cmd = [sys.executable, "-I", "-m", "ahmad.core.importenv"]
    data = stdin.encode() if isinstance(stdin, str) else stdin
    r = subprocess.run(cmd, input=data, capture_output=True, env=env)  # noqa: S603
    return subprocess.CompletedProcess(r.args, r.returncode, r.stdout.decode(), r.stderr.decode())


@pytest.fixture
def env_file(tmp_path):
    return tmp_path / ".ahmad" / "ahmad.env"


def test_accepts_plain_export_and_spaced_lines(env_file):
    r = run(env_file, "# comment\n\nA=1\nexport B=two\nC = three\r\nEMPTY=\n")
    assert r.returncode == 0, r.stderr
    assert env_file.read_text() == "A=1\nB=two\nC=three\n"
    assert "1" not in r.stdout and "two" not in r.stdout  # never echo values


def test_result_is_private(env_file):
    assert run(env_file, "A=1\n").returncode == 0
    assert win32.others_with_access(env_file) == []
    assert win32.others_with_access(env_file.parent) == []


def test_a_byte_order_mark_is_not_part_of_the_first_key(env_file):
    assert run(env_file, b"\xef\xbb\xbfA=1\r\n").returncode == 0
    assert env_file.read_text() == "A=1\n"


def test_merges_over_existing_keys(env_file):
    assert run(env_file, "A=old\nB=keep\n").returncode == 0
    assert run(env_file, "A=new\n").returncode == 0
    assert env_file.read_text() == "A=new\nB=keep\n"


@pytest.mark.parametrize(
    "bad", ["just PAYLOAD", "1BAD=PAYLOAD", "A-B=PAYLOAD", "=PAYLOAD", "A=PAY\0LOAD"]
)
def test_rejects_unparseable_line_and_changes_nothing(env_file, bad):
    assert run(env_file, "A=1\n").returncode == 0
    before = env_file.read_bytes()
    r = run(env_file, f"B=2\n{bad}\n")
    assert r.returncode != 0
    assert "line 2" in r.stderr and "PAY" not in r.stderr  # says where, never what
    assert env_file.read_bytes() == before


def test_utf16_staging_file_changes_nothing(env_file):
    assert run(env_file, "A=1\n").returncode == 0
    r = run(env_file, "B=2\n".encode("utf-16"))  # what `>` writes in Windows PowerShell
    assert r.returncode != 0 and "UTF-8" in r.stderr
    assert env_file.read_text() == "A=1\n"


def test_what_is_imported_is_what_core_reads(env_file, tmp_path, monkeypatch):
    monkeypatch.setenv("AHMAD_ENV_FILE", str(tmp_path / "elsewhere.env"))  # no variable moves the secrets
    assert run(env_file, "AHMAD_OWNER=somebody\n").returncode == 0
    env = {k: v for k, v in os.environ.items() if k.upper() != "AHMAD_OWNER"}
    env["USERPROFILE"] = str(tmp_path)
    code = "from ahmad.core.config import Settings; print(Settings().ahmad_owner)"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)  # noqa: S603
    assert r.stdout.strip() == "somebody", r.stderr
