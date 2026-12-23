# Runs AS ahmad, fed over stdin by `ahmad-setup.ps1 deploy`: builds one commit as a new release and
# switches to it. Nothing here is elevated, and everything it touches belongs to ahmad or to the shared
# work folder. Keep this file ASCII.
param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$Sha,
    [Parameter(Mandatory)][string]$Owner
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$work = Join-Path $env:ProgramData 'Ahmad\work'
$release = Join-Path $env:USERPROFILE "releases\$($Sha.Substring(0, 12))"
$marker = Join-Path $release '.deployed'

# Each release is built where it will run (a venv cannot be moved) and marked only after uv succeeds, so a
# failed deploy leaves the old release live.
# shortcut: releases are never pruned; add pruning if disk gets tight.
if (-not (Test-Path -LiteralPath $marker)) {
    if (Test-Path -LiteralPath $release) { Remove-Item -LiteralPath $release -Recurse -Force }
    Expand-Archive -LiteralPath (Join-Path $work "inbox\$Sha.zip") -DestinationPath $release
    $uv = Join-Path $env:ProgramFiles 'WinGet\Links\uv.exe'
    if (-not (Test-Path -LiteralPath $uv)) { throw 'uv is not installed for every account: run the deps step' }
    Push-Location -LiteralPath $release
    $ErrorActionPreference = 'Continue'  # uv reports progress on stderr, which is not a failure
    # video: the video factory's voice and ffmpeg. calls: two-way calls (spec/SPEC-calls.md, section 11)
    & $uv sync --locked --python 3.12 --no-dev --extra video --extra calls
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Pop-Location
    if ($code -ne 0) { throw 'uv sync failed; the previous release is still live' }
    New-Item -ItemType File -Path $marker | Out-Null
}

# Everything that can fail comes before the switch.
foreach ($name in 'notes', 'files', 'backups', 'calls', 'calls\models') {
    New-Item -ItemType Directory -Force -Path (Join-Path $work $name) | Out-Null
}

# core has no built-in owner: record who deployed it
$OutputEncoding = New-Object Text.UTF8Encoding($false)
"AHMAD_OWNER=$Owner" | & (Join-Path $release '.venv\Scripts\python.exe') -I -m ahmad.core.importenv
if ($LASTEXITCODE -ne 0) { throw 'could not record the owner in ahmad.env; the previous release is still live' }

$app = Join-Path $env:USERPROFILE 'app'
$previous = $null
if (Test-Path -LiteralPath $app) {
    $previous = @((Get-Item -LiteralPath $app -Force).Target)[0]
    [IO.Directory]::Delete($app)  # removes the junction, not the release
}
try { New-Item -ItemType Junction -Path $app -Target $release | Out-Null }
catch {
    if ($previous) { New-Item -ItemType Junction -Path $app -Target $previous | Out-Null }
    throw "could not switch to the new release; the previous release is still live: $_"
}
