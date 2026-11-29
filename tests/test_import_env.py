"""Runs the Python that `ahmad-root-setup.sh import-env` embeds, straight from the script text."""

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "ops" / "ahmad-root-setup.sh"
CODE = re.search(r"^IMPORT_ENV_PY=\$\(cat <<'PY'\n(.*?)^PY\n\)", SCRIPT.read_text(), re.S | re.M).group(1)


def run(home: Path, stdin: str) -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    cmd = [sys.executable, "-I", "-c", CODE]
    return subprocess.run(cmd, input=stdin, text=True, capture_output=True, env=env)  # noqa: S603


@pytest.fixture
def home(tmp_path):
    return tmp_path


def env_file(home: Path) -> Path:
    return home / ".ahmad" / "ahmad.env"


def test_accepts_plain_export_and_spaced_lines(home):
    r = run(home, "# comment\n\nA=1\nexport B=two\nC = three\r\nEMPTY=\n")
    assert r.returncode == 0, r.stderr
    assert env_file(home).read_text() == "A=1\nB=two\nC=three\n"
    assert stat.S_IMODE(env_file(home).stat().st_mode) == 0o600
    assert "1" not in r.stdout and "two" not in r.stdout  # never echo values


def test_merges_over_existing_keys(home):
    assert run(home, "A=old\nB=keep\n").returncode == 0
    assert run(home, "A=new\n").returncode == 0
    assert env_file(home).read_text() == "A=new\nB=keep\n"


@pytest.mark.parametrize("bad", ["just SECRETVAL", "1BAD=SECRETVAL", "A-B=SECRETVAL", "=SECRETVAL"])
def test_rejects_unparseable_line_and_changes_nothing(home, bad):
    assert run(home, "A=1\n").returncode == 0
    before = env_file(home).read_text()
    r = run(home, f"B=2\n{bad}\n")
    assert r.returncode != 0
    assert "line 2" in r.stderr and "SECRETVAL" not in r.stderr  # says where, never what
    assert env_file(home).read_text() == before


def test_root_script_shreds_only_after_successful_import():
    text = SCRIPT.read_text()
    body = text[text.index("step_import_env() {") :]
    body = body[: body.index("\n}\n")]
    assert re.search(r"if ! .*python3 -I -c \"\$\{IMPORT_ENV_PY\}\"", body, re.S)
    guard = body.index('python3 -I -c "${IMPORT_ENV_PY}"')
    assert guard < body.index("die ", guard) < body.index("fi", guard) < body.index("shred")
