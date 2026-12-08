import getpass
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from ahmad.core import doctor, win32

EVERYONE = "S-1-1-0"


def let_everyone_in(path):
    subprocess.run(["icacls", str(path), "/grant", f"*{EVERYONE}:R"], check=True, capture_output=True)  # noqa: S603, S607


def test_broken_check_does_not_hide_others(monkeypatch):
    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(doctor, "CHECKS", [boom, doctor._python])
    results = doctor.run_checks()
    assert len(results) == 2
    assert results[0].ok is False and "crashed" in results[0].detail
    assert results[1].name == "python"


def pulled(monkeypatch, *names):
    class Tags:
        def json(self):
            return {"models": [{"name": n} for n in names]}

    monkeypatch.setattr(doctor.httpx, "get", lambda *a, **k: Tags())


def test_doctor_notices_a_label_model_that_was_never_pulled(monkeypatch):
    monkeypatch.setenv("AHMAD_LOCAL_MODEL", "chat:3b")
    monkeypatch.setenv("AHMAD_LABEL_MODEL", "big:8b")
    pulled(monkeypatch, "chat:3b")  # an install that followed the old README
    chat, label = doctor._local_model(), doctor._label_model()
    assert chat.ok and not label.ok and label.fix == "ollama pull big:8b"
    pulled(monkeypatch, "chat:3b", "big:8b")
    assert doctor._label_model().ok
    monkeypatch.setenv("AHMAD_LABEL_MODEL", "")  # empty: the chat model does the label
    assert doctor._label_model().ok


def test_doctor_finds_a_model_named_without_its_tag(monkeypatch):
    monkeypatch.setenv("AHMAD_LABEL_MODEL", "llama3.1")  # Ollama means llama3.1:latest
    pulled(monkeypatch, "llama3.1:latest")
    assert doctor._label_model().ok
    pulled(monkeypatch, "llama3.1:8b")  # a different tag is a different model
    assert not doctor._label_model().ok


def test_env_file_must_be_private(tmp_path, monkeypatch):
    f = tmp_path / "ahmad.env"
    f.write_text("X=1\n")
    monkeypatch.setattr(doctor, "ENV_FILE", f)
    let_everyone_in(f)
    c = doctor._env_file()
    assert c.ok is False and EVERYONE in c.detail and "icacls" in c.fix
    win32.make_private(f)
    assert doctor._env_file().ok is True


def test_env_file_must_be_a_regular_file(tmp_path, monkeypatch):
    d = tmp_path / "ahmad.env"
    d.mkdir()
    monkeypatch.setattr(doctor, "ENV_FILE", d)
    assert doctor._env_file().ok is False


def test_owner_must_be_a_user_here(monkeypatch):
    monkeypatch.setenv("AHMAD_OWNER", "no-such-user-here")
    assert doctor._owner().ok is False
    monkeypatch.setenv("AHMAD_OWNER", "")
    assert doctor._owner().ok is False
    monkeypatch.setenv("AHMAD_OWNER", getpass.getuser())
    assert doctor._owner().ok is True


def test_notes_dir_must_be_writable(tmp_path, monkeypatch):
    monkeypatch.setenv("AHMAD_WORK", str(tmp_path))
    assert doctor._notes().ok is False  # missing
    (tmp_path / "notes").write_text("a file where the folder should be")
    assert doctor._notes().ok is False
    (tmp_path / "notes").unlink()
    (tmp_path / "notes").mkdir()
    assert doctor._notes().ok is True
    assert list((tmp_path / "notes").iterdir()) == []  # the probe leaves nothing behind


def test_store_must_be_private(tmp_path, monkeypatch):
    monkeypatch.setenv("AHMAD_HOME", str(tmp_path / "home"))
    assert doctor._store().ok is True


def _fake_get(status):
    def get(url, **kw):
        return httpx.Response(status, request=httpx.Request("GET", url))

    return get


def test_http_check_requires_success_status(monkeypatch):
    for status, ok in ((200, True), (204, True), (401, False), (404, False), (503, False)):
        monkeypatch.setattr(doctor.httpx, "get", _fake_get(status))
        c = doctor._ollama()
        assert c.ok is ok, status
        assert bool(c.fix) is not ok, status  # repair hint only when broken


def test_run_with_a_bad_owner_exits_78(monkeypatch):
    from typer.testing import CliRunner

    from ahmad.cli import app

    monkeypatch.setenv("AHMAD_OWNER", "no-such-user-here")
    assert CliRunner().invoke(app, ["run"]).exit_code == 78


@pytest.mark.parametrize("folder", [False, True])
def test_the_suggested_repair_removes_every_other_grant(tmp_path, folder):
    target = tmp_path / "secret"
    target.mkdir() if folder else target.write_text("X=1\n")
    let_everyone_in(target)
    if folder:  # Guests: no entry for the folder itself, only for the folders made inside it
        grant = ["icacls", str(target), "/grant", "*S-1-5-32-546:(CI)(IO)R"]
        subprocess.run(grant, check=True, capture_output=True)  # noqa: S603
        assert "S-1-5-32-546" in win32.others_with_access(target)
    powershell = Path(os.environ["SYSTEMROOT"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    fix = doctor._private_fix(target)
    # one command that only takes away: /reset would first hand out whatever the folder above allows
    assert fix.count("icacls") == 1 and "/reset" not in fix
    cmd = [str(powershell), "-NoProfile", "-NonInteractive", "-Command", fix]
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
    assert win32.others_with_access(target) == []
    assert win32.ADMINISTRATORS in win32.file_sids(target)
    # a file can need the repair for another reason while nobody else is on it
    cmd[-1] = doctor._private_fix(target)
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
    (target / "new" if folder else target).write_text("still yours\n")
    if folder:  # a folder made inside it must not get the Guests entry that only subfolders inherited
        (target / "sub").mkdir()
        assert win32.others_with_access(target / "sub") == []


def test_doctor_notices_an_ollama_that_is_not_on_this_laptop(monkeypatch):
    monkeypatch.setenv("AHMAD_OLLAMA_URL", "http://192.168.1.5:11434")
    monkeypatch.setattr(doctor.httpx, "get", lambda *a, **k: pytest.fail("asked another machine"))
    check = doctor._ollama()
    assert not check.ok and "not on this laptop" in check.detail
