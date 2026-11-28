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
