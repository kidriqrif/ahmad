<#
.SYNOPSIS
Installs or updates the voice frontend and the chat window for the current user: their own venv, the Kokoro
voice files, the speaker model, the speech-to-text model and shortcuts that start both at sign-in. Runs as you, never elevated.
Run it again after pulling to update.

.PARAMETER Start
Also start (or restart) it now.

.PARAMETER NoAutostart
Do not add the sign-in shortcut.

Keep this file ASCII: Windows PowerShell reads a script without a byte order mark as ANSI.
#>
[CmdletBinding()]
param([switch]$Start, [switch]$NoAutostart)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # the download progress bar makes Windows PowerShell crawl

$Kokoro = 'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0'
$VoiceFiles = @{
    'kokoro-v1.0.int8.onnx' = '6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb'
    'voices-v1.0.bin'       = 'bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d'
}
# Who is speaking: WeSpeaker ResNet34 (CC BY 4.0), pinned to one commit.
$SpeakerUrl = 'https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/f0c48c298fd835726c27956a5d617bad7115627e'
$SpeakerModel = 'voxceleb_resnet34_LM.onnx'
$SpeakerSha256 = '7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068'
# The wake word "hey Jarvis": three small ONNX files from openWakeWord's v0.5.1 release (CC BY-NC-SA 4.0,
# fine for one person's own use, which is why they are fetched here and never committed).
$WakeUrl = 'https://github.com/dscripka/openWakeWord/releases/download/v0.5.1'
$WakeFiles = @{
    'hey_jarvis_v0.1.onnx'  = '94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb'
    'melspectrogram.onnx'   = 'ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f'
    'embedding_model.onnx'  = '70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f'
}

function Write-Step([string]$Message) { Write-Information "[ahmad-voice] $Message" -InformationAction Continue }

function Invoke-Tool([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

function Exit-Voice([string]$Venv) {
    # Stops a running frontend from this venv, so its files can be replaced. True if there was one.
    $inside = $Venv.TrimEnd('\') + '\'  # not a neighbour whose name merely starts the same way
    $running = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($inside, [StringComparison]::OrdinalIgnoreCase) })
    foreach ($p in $running) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($running.Count) { Start-Sleep -Seconds 1 }
    return [bool]$running.Count
}

function Get-VoiceFile([string]$Folder, [string]$Name, [string]$Sha256, [string]$From = $Kokoro) {
    # A file is only ever left in place if it matches the pinned hash.
    $path = Join-Path $Folder $Name
    if ((Test-Path -LiteralPath $path) -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $Sha256) { return }
    Write-Step "downloading $Name"
    $part = "$path.part"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri "$From/$Name" -OutFile $part
    if ((Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -ne $Sha256) {
        Remove-Item -LiteralPath $part
        throw "$Name does not match its pinned hash"
    }
    Move-Item -LiteralPath $part -Destination $path -Force
}

function Install-Shortcut([string]$Name, [string]$Program, [string]$Arguments, [string]$Folder) {
    $link = Join-Path ([Environment]::GetFolderPath('Startup')) "$Name.lnk"
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    $shortcut.TargetPath = $Program
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $Folder
    $shortcut.IconLocation = Join-Path $Folder 'venv\Lib\site-packages\ahmad\ahmad.ico'
    $shortcut.Save()
    Write-Step "starts at sign-in: $link"
}

function Install-Voice([string]$Repo, [string]$App, [bool]$Autostart, [bool]$StartNow) {
    $venv = Join-Path $App 'venv'
    $voice = Join-Path $App 'voice'
    New-Item -ItemType Directory -Force -Path $voice | Out-Null
    $wasRunning = Exit-Voice $venv

    $program = Join-Path $venv 'Scripts\ahmad-voicew.exe'
    $window = Join-Path $venv 'Scripts\ahmad-window.exe'
    $hands = Join-Path $venv 'Scripts\ahmad-handsw.exe'
    try {
        # A separate, non-editable venv: a plain `uv sync` in the repo drops the voice extra, and the running
        # program should not change under you while you edit. The version rarely changes, so force the rebuild.
        Write-Step "venv: $venv"
        $before = $env:UV_PROJECT_ENVIRONMENT
        Push-Location -LiteralPath $Repo
        try {
            $env:UV_PROJECT_ENVIRONMENT = $venv
            Invoke-Tool 'uv' @('sync', '--locked', '--python', '3.12', '--no-dev', '--no-editable', '--extra', 'voice', '--extra', 'hands', '--reinstall-package', 'ahmad', '--quiet')
        }
        finally {
            $env:UV_PROJECT_ENVIRONMENT = $before
            Pop-Location
        }

        foreach ($name in $VoiceFiles.Keys) { Get-VoiceFile $voice $name $VoiceFiles[$name] }
        Get-VoiceFile $voice $SpeakerModel $SpeakerSha256 $SpeakerUrl
        foreach ($name in $WakeFiles.Keys) { Get-VoiceFile $voice $name $WakeFiles[$name] $WakeUrl }

        Write-Step 'speech-to-text model'
        Invoke-Tool (Join-Path $venv 'Scripts\ahmad-voice.exe') @('fetch')  # the one voice.env names

        $settings = Join-Path $App 'voice.env'
        if (-not (Test-Path -LiteralPath $settings)) {
            @(
                '# ahmad-voice settings; after editing, run this again from the repository:'
                '#   powershell -NoProfile -ExecutionPolicy RemoteSigned -File ops\install-voice.ps1 -Start'
                '#AHMAD_VOICE=am_michael'
                '#AHMAD_STT_MODEL=base.en'
                '# a free key from console.groq.com: what you say, once it passes the voice check, is sent to Groq,'
                '# which hears better. Without it everything is heard on this laptop'
                '#GROQ_API_KEY='
                '#AHMAD_TTS_MODEL=kokoro-v1.0.int8.onnx'
                '#AHMAD_HOTKEY=win+alt+a'
                '# seconds of quiet before Ahmad decides you have finished; lower is snappier but may cut you off'
                '#AHMAD_END_SILENCE=0.8'
                '# "hey Jarvis" wakes Ahmad once he has learnt your voice; 0 turns it off'
                '#AHMAD_WAKE=1'
            ) | Set-Content -LiteralPath $settings -Encoding UTF8
        }

        if ($Autostart) {
            Install-Shortcut 'Ahmad voice' $program 'run' $App
            Install-Shortcut 'Ahmad window' $window '' $App
            Install-Shortcut 'Ahmad hands' $hands '' $App
        }
    }
    catch {
        # what was stopped for the update goes back up, and the update's own error is what gets reported
        $failure = $_
        if ($wasRunning) {
            foreach ($path in $program, $window, $hands) {
                if (-not (Test-Path -LiteralPath $path)) { continue }
                $extra = @{}
                if ($path -eq $program) { $extra.ArgumentList = 'run' }
                try { Start-Process -FilePath $path -WorkingDirectory $App @extra }
                catch { Write-Warning "could not start $path again: $_" }
            }
        }
        throw $failure
    }

    if ($StartNow -or $wasRunning) {
        Start-Process -FilePath $program -ArgumentList 'run' -WorkingDirectory $App
        Start-Process -FilePath $window -WorkingDirectory $App
        Start-Process -FilePath $hands -WorkingDirectory $App
        Write-Step 'started'
    }
    Write-Step "done. Logs: $(Join-Path $App 'voice.log'), $(Join-Path $App 'window.log'), $(Join-Path $App 'hands.log')"
}

# dot-sourcing (the tests do) only defines the functions
if ($MyInvocation.InvocationName -ne '.') {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if ($me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'run this from a normal, not elevated, PowerShell'
    }
    Install-Voice (Split-Path -Parent $PSScriptRoot) (Join-Path $env:LOCALAPPDATA 'Ahmad') (-not $NoAutostart) ([bool]$Start)
}
