"""The PowerShell in ops/: it parses, stays ASCII, and the parts that protect secrets behave. The tests
dot-source the scripts and call single functions; no setup step is ever run."""

import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import pytest

from ahmad.core import win32

OPS = Path(__file__).parent.parent / "ops"
SETUP = OPS / "ahmad-setup.ps1"
SYSTEM32 = Path(os.environ["SYSTEMROOT"]) / "System32"
POWERSHELL = SYSTEM32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def powershell(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    cmd = [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", *args]
    # pytest may itself run under PowerShell 7, whose module path Windows PowerShell cannot use
    base = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    # cwd: a PowerShell with no LOCALAPPDATA writes its module cache to .\Microsoft\ in the current folder
    return subprocess.run(  # noqa: S603
        cmd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=300,
        env={**base, **(env or {})},
        cwd=tempfile.gettempdir(),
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


def icacls(*args: object) -> None:
    subprocess.run([str(SYSTEM32 / "icacls.exe"), *map(str, args)], check=True, capture_output=True)  # noqa: S603


GUESTS, POWER_USERS = "S-1-5-32-546", "S-1-5-32-547"  # groups these tests are not run by


def test_elevated_steps_run_only_from_a_copy_only_administrators_can_change():
    r = with_setup(
        f"[bool](Get-ReviewProblem '{SETUP}'); "
        "[bool](Get-ReviewProblem (Join-Path $ProgramFilesDir 'Windows NT')); "
        "[bool](Get-ReviewProblem $PowerShellExe)"  # trustworthy, but not under Program Files
    )
    assert r.stdout.split() == ["True", "False", "True"], r.stdout + r.stderr


def test_a_folder_others_can_change_is_noticed(tmp_path):
    icacls(tmp_path, "/grant", f"*{GUESTS}:(OI)(CI)M")
    r = with_setup(f"(Get-OtherWriter '{tmp_path}') -contains '{GUESTS}'")
    assert r.stdout.split() == ["True"], r.stdout + r.stderr


@pytest.mark.parametrize(("through", "refused"), [("real", "False"), ("link", "True")])
def test_a_link_on_the_way_to_the_reviewed_copy_is_refused(tmp_path, through, refused):
    real = tmp_path / "pf" / "real"
    real.mkdir(parents=True)
    (real / "s.ps1").write_text("")
    mklink = [str(SYSTEM32 / "cmd.exe"), "/c", "mklink", "/J", str(tmp_path / "pf" / "link"), str(real)]
    subprocess.run(mklink, check=True, capture_output=True)  # noqa: S603
    r = with_setup(
        "function Get-OtherWriter { }; "  # a temporary folder is yours: this test is about the link only
        f"$ProgramFilesDir = '{tmp_path / 'pf'}'; "
        f"[bool](Get-ReviewProblem '{tmp_path / 'pf' / through / 's.ps1'}')"
    )
    assert r.stdout.split() == [refused], r.stdout + r.stderr


def test_elevated_steps_leave_the_folder_they_were_started_in(tmp_path):
    r = with_setup(
        f"Set-Location -LiteralPath '{tmp_path}'; Protect-Environment; "
        "(Get-Location).Path; [Environment]::CurrentDirectory"
    )
    assert [line.lower() for line in r.stdout.splitlines()] == [str(SYSTEM32).lower()] * 2, r.stderr


def test_the_program_files_folder_itself_is_checked(tmp_path):
    (tmp_path / "s.ps1").write_text("")
    r = with_setup(
        f"function Get-OtherWriter([string]$Path) {{ if ($Path -eq '{tmp_path}') {{ '{GUESTS}' }} }}; "
        f"$ProgramFilesDir = '{tmp_path}'; Get-ReviewProblem '{tmp_path / 's.ps1'}'"
    )
    assert GUESTS in r.stdout.replace("\n", ""), r.stdout + r.stderr


def test_a_grant_that_only_new_items_get_counts_where_things_are_made(tmp_path):
    icacls(tmp_path, "/grant", f"*{GUESTS}:(OI)(CI)(IO)M", "*S-1-3-0:(OI)(CI)(IO)F")
    r = with_setup(
        f"(Get-OtherWriter '{tmp_path}') -contains '{GUESTS}'; "
        f"(Get-OtherWriter '{tmp_path}' -AndInside) -contains '{GUESTS}'; "
        f"(Get-OtherWriter '{tmp_path}' -AndInside) -contains 'S-1-3-0'; "  # CREATOR OWNER: whoever makes it
        f"Assert-AdminFolder '{tmp_path}'"
    )
    assert r.stdout.split() == ["False", "True", "False"], r.stdout + r.stderr
    assert r.returncode != 0 and GUESTS in r.stderr.replace("\n", "")


def test_a_work_folder_is_accepted_only_whole_and_with_no_other_writer(tmp_path):
    me = win32.current_sid()
    icacls(tmp_path, "/grant", f"*{GUESTS}:(OI)(CI)M", f"*{me}:(OI)(CI)F")
    r = with_setup(f"Assert-SharedFolder '{tmp_path}' @('{GUESTS}', '{me}')")
    assert r.returncode == 0, r.stderr
    r = with_setup(f"Assert-SharedFolder '{tmp_path}' @('{GUESTS}', '{me}', '{POWER_USERS}')")
    assert r.returncode != 0 and "half made" in r.stderr
    icacls(tmp_path, "/grant", f"*{POWER_USERS}:(OI)(CI)(IO)M")
    r = with_setup(f"Assert-SharedFolder '{tmp_path}' @('{GUESTS}', '{me}')")
    assert r.returncode != 0 and "can also change" in r.stderr.replace("\n", " ")


@pytest.mark.parametrize(("rights", "blocked"), [("(D)", "False"), ("(OI)(CI)F", "True")])
def test_only_a_full_deny_counts_as_blocking_a_folder(tmp_path, rights, blocked):
    icacls(tmp_path, "/deny", f"*{GUESTS}:{rights}")
    r = with_setup(f"Test-FullDeny '{tmp_path}' '{GUESTS}'")
    assert r.stdout.split() == [blocked], r.stdout + r.stderr


def test_only_the_frontend_from_this_venv_is_stopped():
    r = powershell(
        "-Command",
        f". '{OPS / 'install-voice.ps1'}'; "
        "function Get-CimInstance { "
        r"[pscustomobject]@{ ExecutablePath = 'C:\a\venv\Scripts\python.exe'; ProcessId = 11 }; "
        r"[pscustomobject]@{ ExecutablePath = 'C:\a\venv-old\Scripts\python.exe'; ProcessId = 22 } }; "
        # no real process has these ids
        'function Stop-Process { param($Id, [switch]$Force) "stopped $Id" }; function Start-Sleep { }; '
        r"Exit-Voice 'C:\a\venv'",
    )
    assert r.stdout.split() == ["stopped", "11", "True"], r.stdout + r.stderr


def test_only_loopback_listeners_pass():
    r = with_setup(
        "Test-LoopbackOnly @('127.0.0.1', '::1'); Test-LoopbackOnly @('127.0.0.1', '0.0.0.0'); "
        "Test-LoopbackOnly @('192.168.1.5'); Test-LoopbackOnly @()"
    )
    assert r.stdout.split() == ["True", "False", "False", "False"], r.stderr


def test_ollama_gets_a_startup_link_that_points_at_its_app(tmp_path):
    app = tmp_path / "Ollama" / "ollama app.exe"
    r = with_setup(
        f"Install-OllamaStartup '{tmp_path}' '{app}'; "
        f"(New-Object -ComObject WScript.Shell).CreateShortcut('{tmp_path / 'Ollama.lnk'}').TargetPath"
    )
    assert str(app) in r.stdout, r.stdout + r.stderr


def test_staging_file_survives_a_failed_import(tmp_path):
    staged = tmp_path / "ahmad.env"
    staged.write_bytes(b"A=1\n")
    r = with_setup(f"Import-StagingFile -Path '{staged}' -Importer {{ param($d) 1 }}")
    assert r.returncode != 0 and "kept" in r.stderr
    assert staged.read_bytes() == b"A=1\n"


@pytest.mark.parametrize(("lines", "kept"), [(b"SECRET=hunter2\r\n", False), (b"not a setting\n", True)])
def test_staging_file_is_destroyed_only_after_the_real_importer_takes_it(tmp_path, lines, kept):
    import sys

    staged, target = tmp_path / "staged.env", tmp_path / ".ahmad" / "ahmad.env"
    staged.write_bytes(lines)
    r = with_setup(
        f"Import-StagingFile -Path '{staged}' -Importer {{ param([byte[]]$d) "
        f"Invoke-Fed -Program '{sys.executable}' -Arguments '-I -m ahmad.core.importenv' -InputBytes $d }}",
        env={"USERPROFILE": str(tmp_path)},  # the importer writes to the profile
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


def test_a_release_is_built_and_only_a_good_one_goes_live(tmp_path):
    """The real ahmad-release.ps1, fed the way deploy feeds it, with ahmad's folders redirected to a
    temporary directory and the execution policy a new account starts with."""
    repo = OPS.parent
    git, uv = shutil.which("git"), shutil.which("uv")
    sha = subprocess.run(  # noqa: S603
        [git, "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    home, data, programs = tmp_path / "home", tmp_path / "data", tmp_path / "programs"
    inbox, links = data / "Ahmad" / "work" / "inbox", programs / "WinGet" / "Links"
    for folder in (home, inbox, links):
        folder.mkdir(parents=True)
    shutil.copy(uv, links / "uv.exe")
    archive = inbox / f"{sha}.zip"
    subprocess.run(  # noqa: S603
        [git, "-C", str(repo), "archive", "--format=zip", "-o", str(archive), sha], check=True
    )
    broken = "0" * 40
    with zipfile.ZipFile(inbox / f"{broken}.zip", "w") as z:
        z.writestr("notes.txt", "no project here")

    def deploy(commit: str, first: str = "") -> subprocess.CompletedProcess:
        return with_setup(
            f"$env:USERPROFILE='{home}'; $env:ProgramData='{data}'; "
            "$env:UV_PROJECT_ENVIRONMENT=$null; $env:VIRTUAL_ENV=$null; "
            f"$builder = [IO.File]::ReadAllText('{OPS / 'ahmad-release.ps1'}'); "
            # Windows resets ProgramFiles in every new process, so the fed script has to redirect it
            f"$script = '$env:ProgramFiles=''{programs}''' + [char]10 + '{first}' + [char]10 + "
            f"(Get-ReleaseScript $builder '{commit}' 'o''wner'); "
            "$env:PSExecutionPolicyPreference='Restricted'; "
            "exit (Invoke-Fed -Program $PowerShellExe -Arguments (Get-FedShellArgument) "
            "-InputBytes ([Text.Encoding]::UTF8.GetBytes($script)))"
        )

    def live() -> str:
        return Path(os.readlink(home / "app")).name

    secrets = home / ".ahmad" / "ahmad.env"
    secrets.mkdir(parents=True)  # the owner can't be recorded
    r = deploy(sha)
    assert r.returncode != 0 and "previous release is still live" in r.stderr, r.stdout + r.stderr
    assert not (home / "app").exists()  # so nothing was switched
    secrets.rmdir()

    for _ in range(2):  # the second run finds the release already built
        r = deploy(sha)
        assert r.returncode == 0, r.stdout + r.stderr
        assert live() == sha[:12]
    assert (home / "app" / ".venv" / "Scripts" / "python.exe").is_file()
    assert (home / ".ahmad" / "ahmad.env").read_bytes().split() == [b"AHMAD_OWNER=o'wner"]
    assert (data / "Ahmad" / "work" / "notes").is_dir()

    r = deploy(broken)
    assert r.returncode != 0 and "previous release is still live" in r.stderr
    assert live() == sha[:12]

    # a switch that fails half way puts the old junction back
    other = "1" * 40
    built = home / "releases" / other[:12]
    built.mkdir()
    (built / ".deployed").write_text("")
    venv = home / "releases" / sha[:12] / ".venv"
    mklink = [str(SYSTEM32 / "cmd.exe"), "/c", "mklink", "/J", str(built / ".venv"), str(venv)]
    subprocess.run(mklink, check=True, capture_output=True)  # noqa: S603
    no_junction = (  # sits inside single quotes in the command that builds the fed script
        f"function New-Item {{ if (($args -join '' '') -like ''*Junction*{other[:12]}*'') "
        "{ throw ''no'' }; Microsoft.PowerShell.Management\\New-Item @args }"
    )
    r = deploy(other, first=no_junction)
    assert r.returncode != 0 and "could not switch" in r.stderr.replace("\n", ""), r.stdout + r.stderr
    assert live() == sha[:12]
