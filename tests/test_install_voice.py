"""install-voice.ps1: an update that fails puts back what it stopped. Everything that would touch processes,
the network or the Startup folder is faked."""

import pytest
from test_setup_scripts import OPS, powershell


@pytest.mark.parametrize(
    ("broken", "fail_first_start"), [("Invoke-Tool", False), ("Get-VoiceFile", False), ("Invoke-Tool", True)]
)
def test_a_failed_update_starts_the_frontend_again(tmp_path, broken, fail_first_start):
    scripts = tmp_path / "app" / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    for name in ("ahmad-voicew.exe", "ahmad-window.exe"):  # hands is missing, so it is not started
        (scripts / name).write_bytes(b"")
    fail = "if ($FilePath -like '*voicew.exe') { throw 'no start' }; " if fail_first_start else ""
    r = powershell(
        "-Command",
        f". '{OPS / 'install-voice.ps1'}'; "
        "function Exit-Voice { $true }; function Invoke-Tool { }; function Get-VoiceFile { }; "
        "function Install-Shortcut { }; "
        f"function {broken} {{ throw 'update broke' }}; "
        "function Start-Process { param($FilePath, $ArgumentList, $WorkingDirectory) "
        f'{fail}"started $(Split-Path -Leaf $FilePath) $ArgumentList" }}; '
        f"Install-Voice '{tmp_path}' '{tmp_path / 'app'}' $false $false",
    )
    started = [line.split()[1:] for line in r.stdout.splitlines() if line.startswith("started ")]
    voice = [] if fail_first_start else [["ahmad-voicew.exe", "run"]]
    assert started == [*voice, ["ahmad-window.exe"]], r.stdout + r.stderr
    assert r.returncode != 0 and "update broke" in r.stderr
