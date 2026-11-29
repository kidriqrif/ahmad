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


def _fake_get(status):
    def get(url, **kw):
        return httpx.Response(status, request=httpx.Request("GET", url))

    return get


def test_http_check_requires_success_status(monkeypatch):
    for status, ok in ((200, True), (204, True), (401, False), (404, False), (503, False)):
        monkeypatch.setattr(doctor.httpx, "get", _fake_get(status))
        assert doctor._ollama().ok is ok, status


def test_run_stub_exits_78_so_systemd_does_not_restart_loop():
    from typer.testing import CliRunner

    from ahmad.cli import app

    assert CliRunner().invoke(app, ["run"]).exit_code == 78
