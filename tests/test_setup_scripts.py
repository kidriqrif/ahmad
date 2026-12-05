"""The PowerShell in ops/: it parses, stays ASCII, and the parts that protect secrets behave. The tests
dot-source the scripts and call single functions; no setup step is ever run."""

import os
import subprocess
from pathlib import Path

import pytest

OPS = Path(__file__).parent.parent / "ops"
SETUP = OPS / "ahmad-setup.ps1"
SYSTEM32 = Path(os.environ["SYSTEMROOT"]) / "System32"
POWERSHELL = SYSTEM32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def powershell(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    cmd = [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", *args]
    return subprocess.run(  # noqa: S603
        cmd, capture_output=True, text=True, errors="replace", timeout=120, env={**os.environ, **(env or {})}
    )


def with_setup(code: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return powershell("-Command", f"$ProgressPreference='SilentlyContinue'; . '{SETUP}'; {code}", env=env)


@pytest.mark.parametrize("script", sorted(OPS.glob("*.ps1")), ids=lambda p: p.name)
def test_script_parses_and_is_ascii(script):
    script.read_bytes().decode("ascii")  # Windows PowerShell would read anything else as ANSI
    r = powershell(
        "-Command",
        f"$e = $null; [void][Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, "
        "[ref]$e); $e | ForEach-Object { $_.ToString() }; exit @($e).Count",
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_help_lists_the_steps():
    r = powershell("-File", str(SETUP))
    assert r.returncode == 0, r.stderr
    assert "import-env" in r.stdout and "deploy" in r.stdout


def test_elevated_steps_run_only_from_the_reviewed_copy():
    r = with_setup(
        f"Test-ReviewedCopy '{OPS}'; "
        "Test-ReviewedCopy (Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Ahmad')"
    )
    assert r.stdout.split() == ["False", "True"], r.stderr


def test_only_loopback_listeners_pass():
    r = with_setup(
        "Test-LoopbackOnly @('127.0.0.1', '::1'); Test-LoopbackOnly @('127.0.0.1', '0.0.0.0'); "
        "Test-LoopbackOnly @('192.168.1.5'); Test-LoopbackOnly @()"
    )
    assert r.stdout.split() == ["True", "False", "False", "False"], r.stderr


def test_staging_file_survives_a_failed_import(tmp_path):
    staged = tmp_path / "ahmad.env"
    staged.write_bytes(b"A=1\n")
    r = with_setup(f"Import-StagingFile -Path '{staged}' -Importer {{ param($d) 1 }}")
    assert r.returncode != 0 and "kept" in r.stderr
    assert staged.read_bytes() == b"A=1\n"


@pytest.mark.parametrize(("lines", "kept"), [(b"SECRET=hunter2\r\n", False), (b"not a setting\n", True)])
def test_staging_file_is_destroyed_only_after_the_real_importer_takes_it(tmp_path, lines, kept):
    import sys

    staged, target = tmp_path / "staged.env", tmp_path / "home" / "ahmad.env"
    staged.write_bytes(lines)
    r = with_setup(
        f"Import-StagingFile -Path '{staged}' -Importer {{ param([byte[]]$d) "
        f"Invoke-Fed -Program '{sys.executable}' -Arguments '-I -m ahmad.core.importenv' -InputBytes $d }}",
        env={"AHMAD_ENV_FILE": str(target)},
    )
    assert (r.returncode != 0) is kept, r.stdout + r.stderr
    assert staged.exists() is kept and target.exists() is not kept
    assert "hunter2" not in r.stdout + r.stderr
    if not kept:
        assert target.read_bytes() == b"SECRET=hunter2\r\n"


@pytest.mark.parametrize(
    ("script", "code"),
    [
        # a native program writing to stderr must not abort the build, and non-ASCII must arrive intact
        ("& cmd /c 'echo progress 1>&2'\nif ('café'.Length -eq 4) { 'built' }", 0),
        ("$ErrorActionPreference = 'Stop'\nthrow 'build failed'", 1),
    ],
)
def test_a_script_fed_to_a_child_shell_runs_and_reports(tmp_path, script, code):
    fed = tmp_path / "fed.ps1"
    fed.write_text(script, encoding="utf-8")
    r = with_setup(
        f"$bytes = [IO.File]::ReadAllBytes('{fed}'); "
        "exit (Invoke-Fed -Program $PowerShellExe -Arguments (Get-FedShellArgument) -InputBytes $bytes)"
    )
    assert r.returncode == code, r.stdout + r.stderr
    assert ("built" in r.stdout) is (code == 0)


def test_command_line_for_the_other_account_stays_short():
    r = with_setup("(Get-FedShellArgument).Length + $PowerShellExe.Length")
    assert int(r.stdout) < 900, r.stdout  # CreateProcessWithLogonW takes at most 1024 characters


def test_a_voice_file_with_the_wrong_hash_is_never_left_behind(tmp_path):
    voice = OPS / "install-voice.ps1"
    r = powershell(
        "-Command",
        f". '{voice}'; function Invoke-WebRequest {{ param([switch]$UseBasicParsing, $Uri, $OutFile) "
        f"Set-Content -LiteralPath $OutFile -Value 'tampered' }}; "
        f"Get-VoiceFile '{tmp_path}' 'voices-v1.0.bin' ('0' * 64)",
    )
    assert r.returncode != 0 and "pinned hash" in r.stderr
    assert list(tmp_path.iterdir()) == []
