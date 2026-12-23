"""Runs `python -I -m ahmad.core.importenv`, the way `ops\ahmad-setup.ps1 import-env` runs it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ahmad.core import crosspost, importenv, win32
from ahmad.core.config import Settings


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


def test_off_switches_calls_comfy_and_crossposting_off(env_file):
    assert run(env_file, "AHMAD_CALLS=off\nAHMAD_COMFY_URL=off\nCROSSPOST_TO=off\n").returncode == 0
    s = Settings(_env_file=env_file)
    assert not s.ahmad_calls and not s.ahmad_comfy_url
    assert crosspost.wanted(s) == [] and crosspost.enabled(s) == []


def test_a_blank_key_is_left_as_it_was_and_named_without_its_value(env_file):
    assert run(env_file, "AHMAD_CALLS=MARKER\nB=keep\n").returncode == 0
    r = run(env_file, "ahmad_calls=\nUNSET=\n#B=\n")
    assert r.returncode == 0 and env_file.read_text() == "AHMAD_CALLS=MARKER\nB=keep\n"
    assert r.stdout.splitlines()[1].endswith("left as they are in ahmad.env: AHMAD_CALLS")
    assert "MARKER" not in r.stdout


def test_a_new_value_wins_over_the_same_key_in_another_case(env_file):
    assert run(env_file, "youtube_privacy=public\n").returncode == 0
    assert run(env_file, "YOUTUBE_PRIVACY=private\n").returncode == 0
    assert env_file.read_text() == "YOUTUBE_PRIVACY=private\n"


def test_a_byte_order_mark_is_not_part_of_the_first_key(env_file):
    assert run(env_file, b"\xef\xbb\xbfA=1\r\n").returncode == 0
    assert env_file.read_text() == "A=1\n"


def test_merges_over_existing_keys(env_file):
    assert run(env_file, "A=old\nB=keep\n").returncode == 0
    assert run(env_file, "A=new\n").returncode == 0
    assert env_file.read_text() == "A=new\nB=keep\n"


@pytest.mark.parametrize("bad", ["just PAYLOAD", "1BAD=PAYLOAD", "A-B=PAYLOAD", "=PAYLOAD", "A=PAY\0LOAD"])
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


def test_a_value_with_a_line_break_cannot_add_a_setting(tmp_path):
    with pytest.raises(SystemExit):
        importenv.append_lines(tmp_path / "a.env", ["A_TOKEN=x\nAHMAD_OWNER=someone"])
    assert not (tmp_path / "a.env").exists()
