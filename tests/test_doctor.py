import httpx

from ahmad.core import doctor


def test_broken_check_does_not_hide_others(monkeypatch):
    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(doctor, "CHECKS", [boom, doctor._python])
    results = doctor.run_checks()
    assert len(results) == 2
    assert results[0].ok is False and "crashed" in results[0].detail
    assert results[1].name == "python"


def test_env_file_permissions(tmp_path, monkeypatch):
    f = tmp_path / "ahmad.env"
    f.write_text("X=1\n")
    monkeypatch.setattr(doctor, "ENV_FILE", f)
    f.chmod(0o644)
    assert doctor._env_file().ok is False
    f.chmod(0o600)
    assert doctor._env_file().ok is True
    f.chmod(0o000)  # passes the mode test, but the service can't read it
    assert doctor._env_file().ok is False


def test_env_file_must_be_a_regular_file(tmp_path, monkeypatch):
    d = tmp_path / "ahmad.env"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(doctor, "ENV_FILE", d)
    assert doctor._env_file().ok is False


def test_ipc_dir_needs_write_and_search(tmp_path, monkeypatch):
    d = tmp_path / "ipc"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(doctor, "IPC_DIR", d)
    assert doctor._ipc().ok is True
    d.chmod(0o600)  # writable but not searchable: no socket can be made inside
    try:
        assert doctor._ipc().ok is False
    finally:
        d.chmod(0o700)


def test_notes_dir_must_be_writable(tmp_path, monkeypatch):
    monkeypatch.setenv("AHMAD_WORK", str(tmp_path))
    assert doctor._notes().ok is False  # missing
    (tmp_path / "notes").mkdir(mode=0o500)
    try:
        assert doctor._notes().ok is False
        (tmp_path / "notes").chmod(0o700)
        assert doctor._notes().ok is True
    finally:
        (tmp_path / "notes").chmod(0o700)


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


def test_run_config_error_exits_78_so_systemd_does_not_restart_loop(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from ahmad.cli import app

    monkeypatch.setenv("AHMAD_IPC_DIR", str(tmp_path / "missing"))
    assert CliRunner().invoke(app, ["run"]).exit_code == 78
