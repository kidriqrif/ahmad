<#
.SYNOPSIS
Sets up and updates Ahmad on this PC. See "Setup" in README.md.

.DESCRIPTION
Rules:
  - Fixed verbs only. No verb takes a path, a package name or a command from its arguments.
  - The elevated verbs (deps, user, svc) run only from the reviewed copy under Program Files, never from
    the working tree, which anything running as you can change. They run no git, uv or Python.
  - Every other verb runs as you, from the repository, and refuses an elevated prompt.
  - Work on the ahmad account's files runs AS ahmad (you type its password), so a planted junction gains
    nothing.
  - ahmad is a standard user: not in Administrators or docker-users, and shut out of your profile.
  - Every step can be run again.

Keep this file ASCII: Windows PowerShell reads a script without a byte order mark as ANSI.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('help', 'deps', 'user', 'svc', 'search', 'deploy', 'import-env', 'calls', 'chats', 'logs', 'doctor')]
    [string]$Step = 'help',
    [Parameter(Position = 1)]
    [ValidateSet('install', 'start', 'stop', 'restart', 'enable', 'disable', 'status')]
    [string]$Action = 'status'
)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'

$AhmadUser = 'ahmad'
$TaskName = 'Ahmad core'
# asked of Windows, not read from environment variables a normal user can change
$DataDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Ahmad'
$WorkDir = Join-Path $DataDir 'work'
$ProgramFilesDir = [Environment]::GetFolderPath('ProgramFiles')
$SystemDir = [Environment]::SystemDirectory
$PowerShellExe = Join-Path $SystemDir 'WindowsPowerShell\v1.0\powershell.exe'

$UvVersion = '0.13.10'       # builds every release; bump only after review
$SearxImage = 'docker.io/searxng/searxng:2026.11.28-d96f0ec9b@sha256:cf1291dbfb8f21585ebbaeb2665d5ecd10431c62cbbcf6503301f362a9c3f6db'
$SearxPort = 8888

# The speech models of two-way calls (spec/SPEC-calls.md, section 11). Each name has the SHA-256 of the file it
# must be: the same tables as WHISPER_FILES in ahmad/core/callmodels.py and MODEL_FILES in ahmad/core/studio.py
# (a test checks that they agree). Nothing is ever downloaded. The hashes are public SHA-256 digests of model
# files, not secrets: the gitleaks:allow marker on the tokenizer.json line keeps a secret scanner quiet.
$WhisperDir = 'faster-whisper-small.en'
$WhisperFiles = [ordered]@{
    'config.json'     = '666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae'
    'model.bin'       = '62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a'
    'tokenizer.json'  = '929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df'  # gitleaks:allow
    'vocabulary.txt'  = 'ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf'
}
$KokoroFiles = [ordered]@{
    'kokoro-v1.0.int8.onnx' = '6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb'
    'voices-v1.0.bin'       = 'bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d'
}

$Administrators = 'S-1-5-32-544'
$LocalSystem = 'S-1-5-18'
$UsersGroup = 'S-1-5-32-545'
$TrustedInstaller = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
$Placeholders = 'S-1-3-0', 'S-1-3-4'  # CREATOR OWNER, OWNER RIGHTS: whoever makes or owns the item
$WriteRights = 0x500D0046  # write, append, delete, change permissions or owner, and the generic forms

function Write-Step([string]$Message) { Write-Information "[ahmad] $Message" -InformationAction Continue }

function Invoke-Tool([string]$Program, [string[]]$Arguments) {
    # PowerShell carries on after a program fails unless told otherwise.
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

function Test-Elevated {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-OtherWriter([string]$Path, [switch]$AndInside) {
    # Accounts besides Windows and the administrators that own this item or may change it.
    # -AndInside: also by an entry that only what is created inside it gets.
    $trusted = @($Administrators, $LocalSystem, $TrustedInstaller) + $Placeholders
    $acl = Get-Acl -LiteralPath $Path
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin $trusted) { $owner }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if (-not $AndInside -and ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
        if (([int]$rule.FileSystemRights -band $WriteRights) -and $rule.IdentityReference.Value -notin $trusted) { $rule.IdentityReference.Value }
    }
}

function Get-ReviewProblem([string]$Path) {
    # Why the elevated steps may not run from this script file; nothing if they may.
    $root = $ProgramFilesDir.TrimEnd('\')
    if (-not $Path.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) { return "$Path is not under $root" }
    while ($Path.Length -ge $root.Length) {  # Program Files itself too
        if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { return "$Path is a link" }
        $others = @(Get-OtherWriter $Path)
        if ($others.Count) { return "$Path can be changed by $($others -join ', ')" }
        $Path = Split-Path -Parent $Path
    }
}

function Get-FedShellArgument {
    # A child shell that runs the script it reads from stdin. A process started with another account's
    # password gets a command line of at most 1024 characters, so scripts cannot go on it.
    '-NoProfile -NonInteractive -Command "& ([scriptblock]::Create(' +
    '(New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)).ReadToEnd()))"'
}

function Invoke-Fed {
    # Run a program, write bytes to its stdin, pass its output on and return its exit code. With a
    # password it runs as ahmad, with ahmad's own profile and environment.
    param(
        [Parameter(Mandatory)][string]$Program,
        [string]$Arguments = '',
        [byte[]]$InputBytes = (New-Object byte[] 0),
        [Security.SecureString]$Password
    )
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $Program
    $info.Arguments = $Arguments
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    if ($Password) {
        $info.UserName = $AhmadUser
        $info.Domain = [Environment]::MachineName
        $info.Password = $Password
        $info.LoadUserProfile = $true
        $info.WorkingDirectory = $SystemDir
    }
    $process = [Diagnostics.Process]::Start($info)
    $out = $process.StandardOutput.ReadToEndAsync()
    $err = $process.StandardError.ReadToEndAsync()
    try {
        # the raw stream: the text writer around it could add a byte order mark of its own
        $process.StandardInput.BaseStream.Write($InputBytes, 0, $InputBytes.Length)
        $process.StandardInput.BaseStream.Close()
    }
    catch [IO.IOException] {
        Write-Step 'the program closed its input early'
    }
    $process.WaitForExit()
    [Console]::Out.Write($out.Result)
    [Console]::Error.Write($err.Result)
    return $process.ExitCode
}

function Read-AhmadPassword {
    Read-Host -AsSecureString "Password of the '$AhmadUser' account"
}

function Import-StagingFile {
    # Reads the whole file first, and destroys it only after the importer says every line went in.
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][scriptblock]$Importer)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "nothing to import at $Path" }
    $data = [IO.File]::ReadAllBytes($Path)
    $code = & $Importer $data
    if ($code -ne 0) { throw "import failed; $Path kept and ahmad.env unchanged" }
    [IO.File]::WriteAllBytes($Path, (New-Object byte[] $data.Length))
    Remove-Item -LiteralPath $Path
    Write-Step 'staging file overwritten and deleted'
}

# --- elevated verbs -------------------------------------------------------------------------------------

function Protect-Environment {
    # An elevated shell inherits your PATH and module path, both of which you can write to without rights.
    $env:Path = "$SystemDir;$(Split-Path -Parent $SystemDir);$(Split-Path -Parent $PowerShellExe)"
    $env:PSModulePath = Join-Path $PSHOME 'Modules'
    # Windows also looks for programs and libraries in the folder you started from
    Set-Location -LiteralPath $SystemDir
    [Environment]::CurrentDirectory = $SystemDir
}

function Get-ConsoleOwner {
    # The person signed in at the screen, even if the elevation used another administrator's password.
    $name = (Get-CimInstance Win32_ComputerSystem).UserName
    if (-not $name) { throw 'nobody is signed in at the console; run this at the PC, not remotely' }
    $sid = ([Security.Principal.NTAccount]$name).Translate([Security.Principal.SecurityIdentifier]).Value
    if (($name -split '\\')[-1] -eq $AhmadUser) { throw "sign in as yourself, not as $AhmadUser" }
    [pscustomobject]@{ Name = $name; Sid = $sid; ProfileDir = Get-ProfileDir $sid }
}

function Get-ProfileDir([string]$Sid) {
    $key = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$Sid"
    if (-not (Test-Path -LiteralPath $key)) { return $null }
    (Get-ItemProperty -LiteralPath $key).ProfileImagePath
}

function Get-GroupSid([string]$User) {
    $entry = [ADSI]"WinNT://$([Environment]::MachineName)/$User,user"
    foreach ($group in @($entry.psbase.Invoke('Groups'))) {
        $bytes = ([ADSI]$group).objectSid.Value
        (New-Object Security.Principal.SecurityIdentifier($bytes, 0)).Value
    }
}

function Assert-AhmadAccount {
    $extra = @(Get-GroupSid $AhmadUser | Where-Object { $_ -ne $UsersGroup })
    if ($extra.Count) {
        throw "refusing: $AhmadUser is in extra groups ($($extra -join ', ')); remove it from them first"
    }
}

function Install-Account {
    if (-not (Get-LocalUser -Name $AhmadUser -ErrorAction SilentlyContinue)) {
        Write-Step "creating the standard user '$AhmadUser'"
        $password = Read-Host -AsSecureString "Choose a password for the new '$AhmadUser' account"
        New-LocalUser -Name $AhmadUser -Password $password -PasswordNeverExpires -Description 'Runs Ahmad core. Standard user.' | Out-Null
    }
    if ($UsersGroup -notin @(Get-GroupSid $AhmadUser)) { Add-LocalGroupMember -SID $UsersGroup -Member (Get-LocalUser -Name $AhmadUser) }
    Assert-AhmadAccount
}

function Assert-AdminFolder([string]$Path) {
    # Anyone may create a folder in ProgramData, so one that is already there could be a trap.
    $item = Get-Item -LiteralPath $Path -Force
    $others = @(Get-OtherWriter $Path -AndInside)
    $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    if (-not $item.PSIsContainer -or $isLink -or $others.Count) {
        throw "refusing: $Path was not made by this script, or others can change it ($($others -join ', ')). Look at it, remove it, run again."
    }
}

function Test-FolderRule([string]$Path, [string]$Sid, [string]$Type, [Security.AccessControl.FileSystemRights]$Rights) {
    # An entry of the folder's own with at least these rights, covering it and what inherits from it.
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $rules = (Get-Acl -LiteralPath $Path).GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier])
    [bool]@($rules | Where-Object {
            $_.AccessControlType -eq $Type -and $_.IdentityReference.Value -eq $Sid -and
            ($_.FileSystemRights -band $Rights) -eq $Rights -and
            $_.InheritanceFlags -eq $inherit -and $_.PropagationFlags -eq 'None'
        }).Count
}

function Assert-SharedFolder([string]$Path, [string[]]$Sids) {
    $others = @(Get-OtherWriter $Path -AndInside | Where-Object { $_ -notin $Sids })
    if ($others.Count) { throw "refusing: $($others -join ', ') can also change $Path. Look at it, remove it, run again." }
    # An earlier run may have stopped between making the folder and granting it.
    foreach ($sid in $Sids) {
        if (-not (Test-FolderRule $Path $sid 'Allow' Modify)) {
            throw "$Path looks half made: $sid has no modify right on it. If it holds nothing you want, remove it and run again."
        }
    }
}

function Test-FullDeny([string]$Path, [string]$Sid) { Test-FolderRule $Path $Sid 'Deny' FullControl }

function Install-WorkFolder([string]$OwnerSid, [string]$AhmadSid) {
    $icacls = Join-Path $SystemDir 'icacls.exe'
    if (Test-Path -LiteralPath $DataDir) { Assert-AdminFolder $DataDir }
    else {
        New-Item -ItemType Directory -Path $DataDir | Out-Null
        Invoke-Tool $icacls @($DataDir, '/setowner', "*$Administrators")
        Invoke-Tool $icacls @($DataDir, '/inheritance:r', '/grant:r', "*${LocalSystem}:(OI)(CI)F", "*${Administrators}:(OI)(CI)F")
    }
    # Set once, on creation. Afterwards the folder holds files two users write, and nothing elevated goes
    # back into it. The subfolders are made later by deploy, which runs as ahmad.
    if (Test-Path -LiteralPath $WorkDir) { Assert-SharedFolder $WorkDir @($OwnerSid, $AhmadSid) }
    else {
        Write-Step "work folder $WorkDir, shared by you and $AhmadUser"
        New-Item -ItemType Directory -Path $WorkDir | Out-Null
        Invoke-Tool $icacls @($WorkDir, '/setowner', "*$Administrators")  # whichever administrator ran this
        Invoke-Tool $icacls @($WorkDir, '/grant:r', "*${OwnerSid}:(OI)(CI)M", "*${AhmadSid}:(OI)(CI)M")
    }
}

function Block-OwnerProfile([string]$ProfileDir, [string]$AhmadSid) {
    # An explicit deny, so a later grant to Users or Everyone on your profile cannot let ahmad in.
    # shortcut: something below with its own allow entry, or with inheritance switched off, keeps that
    # access; walk the profile for such items if the owner decides it is worth rewriting their permissions.
    if (Test-FullDeny $ProfileDir $AhmadSid) { return }
    Write-Step "denying $AhmadUser any access to $ProfileDir (this can take a few minutes)"
    Invoke-Tool (Join-Path $SystemDir 'icacls.exe') @($ProfileDir, '/deny', "*${AhmadSid}:(OI)(CI)F")
}

function Install-User {
    $owner = Get-ConsoleOwner
    Install-Account
    $ahmad = (Get-LocalUser -Name $AhmadUser).SID.Value
    Install-WorkFolder $owner.Sid $ahmad
    Block-OwnerProfile $owner.ProfileDir $ahmad
    Write-Step "ready. Next, as yourself: deploy. Then elevated again: svc install"
}

function Install-Dependency {
    $package = Get-AppxPackage -Name Microsoft.DesktopAppInstaller
    if (-not $package) { throw 'winget (App Installer) is not installed' }
    $winget = Join-Path $package.InstallLocation 'winget.exe'
    $common = '--exact', '--scope', 'machine', '--accept-package-agreements', '--accept-source-agreements'
    if (-not (Test-Path -LiteralPath (Join-Path $ProgramFilesDir 'Git\cmd\git.exe'))) {
        Invoke-Tool $winget (@('install', '--id', 'Git.Git') + $common)
    }
    # every time, rather than asking the installed uv its version: nothing elevated runs uv
    Invoke-Tool $winget (@('install', '--id', 'astral-sh.uv', '--version', $UvVersion, '--force') + $common)
    Write-Step "git and uv $UvVersion are installed for every account"
}

function Install-CoreTask {
    $account = Get-LocalUser -Name $AhmadUser
    $profileDir = Get-ProfileDir $account.SID.Value
    if (-not $profileDir -or -not (Test-Path -LiteralPath (Join-Path $profileDir 'app'))) {
        throw 'run deploy first (as yourself): there is no release to start'
    }
    $python = Join-Path $profileDir 'app\.venv\Scripts\python.exe'
    $log = Join-Path $profileDir '.ahmad\core.log'
    $task = @{
        TaskName = $TaskName
        Action   = New-ScheduledTaskAction -Execute $python -Argument "-X utf8 -m ahmad.cli run --log `"$log`"" -WorkingDirectory (Join-Path $profileDir 'app')
        Trigger  = New-ScheduledTaskTrigger -AtStartup
        Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
        User     = "$([Environment]::MachineName)\$AhmadUser"
        RunLevel = 'Limited'
        Force    = $true
    }
    $secure = Read-AhmadPassword
    $task.Password = (New-Object pscredential($task.User, $secure)).GetNetworkCredential().Password
    Register-ScheduledTask @task | Out-Null
    Write-Step "task '$TaskName' registered: it starts with Windows, as $AhmadUser"
    Write-Step "if it will not start, give $AhmadUser 'Log on as a batch job' (secpol.msc)"
}

function Invoke-Service([string]$Verb) {
    switch ($Verb) {
        'install' { Install-CoreTask }
        'start' { Start-ScheduledTask -TaskName $TaskName }
        'stop' { Stop-ScheduledTask -TaskName $TaskName }
        'restart' { Stop-ScheduledTask -TaskName $TaskName; Start-ScheduledTask -TaskName $TaskName }
        'enable' { Enable-ScheduledTask -TaskName $TaskName | Out-Null }
        'disable' { Disable-ScheduledTask -TaskName $TaskName | Out-Null }
        'status' {
            $task = Get-ScheduledTask -TaskName $TaskName
            $info = $task | Get-ScheduledTaskInfo
            Write-Step ("{0}: {1}, last run {2}, last result 0x{3:X}" -f $TaskName, $task.State, $info.LastRunTime, $info.LastTaskResult)
        }
    }
}

# --- verbs that run as you ------------------------------------------------------------------------------

function Install-Search {
    # SearXNG has no Windows build: it runs as a container under Docker Desktop, published to this PC only.
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'install Docker Desktop first, and start it' }
    $folder = Join-Path $env:LOCALAPPDATA 'Ahmad\searxng'
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $settings = Join-Path $folder 'settings.yml'
    if (-not (Test-Path -LiteralPath $settings)) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $secret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
        @"
use_default_settings: true
server:
  secret_key: "$secret"
  limiter: false
  image_proxy: false
search:
  safe_search: 0
  formats: [html, json]
general:
  instance_name: "ahmad-search"
"@ | Set-Content -LiteralPath $settings -Encoding ASCII
    }
    $compose = Join-Path $folder 'compose.yml'
    # Upstream layout (searxng/searxng container/docker-compose.yml). The image needs its default
    # capabilities. The settings are mounted read-only, and FORCE_OWNERSHIP=false keeps the entrypoint from
    # trying to change their owner.
    @"
services:
  searxng:
    image: $SearxImage
    restart: unless-stopped
    ports: ["127.0.0.1:${SearxPort}:8080"]
    environment: ["FORCE_OWNERSHIP=false"]
    volumes:
      - ./settings.yml:/etc/searxng/settings.yml:ro
      - searxng-cache:/var/cache/searxng
    security_opt: ["no-new-privileges:true"]
volumes:
  searxng-cache:
"@ | Set-Content -LiteralPath $compose -Encoding ASCII
    Invoke-Tool 'docker' @('compose', '-f', $compose, 'up', '-d', '--remove-orphans')
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri "http://127.0.0.1:$SearxPort/healthz" | Out-Null
            Write-Step "searxng: healthy on http://127.0.0.1:$SearxPort"
            return
        }
        catch { Start-Sleep -Seconds 2 }
    }
    Write-Step 'searxng: NOT healthy after 60s; container status and logs:'
    & docker compose -f $compose ps -a
    & docker compose -f $compose logs --tail 60
    throw 'searxng did not come up'
}

function Install-PinnedFile([string]$Source, [string]$Folder, [string]$Name, [string]$Sha256) {
    # Copies the CONTENT of one file into $Folder and leaves it there only if it matches the pinned hash
    # (the rule of Get-VoiceFile in install-voice.ps1, with a copy instead of a download). It prints the
    # file's name and OK or failed, never anything from inside the file.
    $path = Join-Path $Folder $Name
    if ((Test-Path -LiteralPath $path -PathType Leaf) -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $Sha256) {
        Write-Step "${Name}: OK, already in place"
        return
    }
    $from = Join-Path $Source $Name
    if (-not (Test-Path -LiteralPath $from -PathType Leaf)) {
        Write-Step "${Name}: failed, not found in $Source"
        throw "$Name is missing from $Source; nothing is ever downloaded here"
    }
    $part = "$path.part"
    # a file in the Hugging Face cache is a symbolic link to a blob: File.Copy follows it, so the copy holds
    # the blob's content (it is checked below that it is not a link)
    [IO.File]::Copy($from, $part, $true)
    $isLink = [bool]((Get-Item -LiteralPath $part -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)
    if ($isLink -or (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -ne $Sha256) {
        Remove-Item -LiteralPath $part -Force
        Write-Step "${Name}: failed, does not match its pinned hash"
        throw "$Name does not match its pinned hash"
    }
    Move-Item -LiteralPath $part -Destination $path -Force
    Write-Step "${Name}: OK"
}

function Get-WhisperSnapshot([string]$Hub) {
    # The newest snapshot folder of Whisper small.en in the Hugging Face cache that holds model.bin; nothing if
    # there is none.
    # shortcut: with two snapshots only the newest is tried; if it is not the pinned one, the step refuses.
    $snapshots = Join-Path $Hub 'models--Systran--faster-whisper-small.en\snapshots'
    if (-not (Test-Path -LiteralPath $snapshots -PathType Container)) { return }
    Get-ChildItem -LiteralPath $snapshots -Directory |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'model.bin') } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}

function Install-OwnerFolder([string]$Path) {
    # A folder in the shared work folder that only you can change and ahmad can read. What you copy into it cannot
    # be sent elsewhere by a link that ahmad put there: it is made with its access list in one step, and one that
    # someone else made is refused. ahmad cannot rename or delete it either (Modify on the parent does not reach it).
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    if (-not (Test-Path -LiteralPath $Path)) {
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner($me)
        foreach ($entry in @($me.Value, 'FullControl'), @($LocalSystem, 'FullControl'), @($Administrators, 'FullControl'), @($UsersGroup, 'ReadAndExecute')) {
            $sid = New-Object Security.Principal.SecurityIdentifier $entry[0]
            $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule $sid, $entry[1], 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
        }
        [IO.Directory]::CreateDirectory($Path, $acl) | Out-Null
    }
    $isLink = [bool]((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)
    $others = @(Get-OtherWriter $Path -AndInside | Where-Object { $_ -ne $me.Value })
    if ($isLink -or $others.Count) {
        throw "refusing: $Path was not made by this step, or others can change it ($($others -join ', ')). Look at it, remove it, run again."
    }
}

function Install-CallModel([string]$Work, [string]$Hub, [string]$Voice) {
    # Core copies and hashes these files again before it loads them.
    if (-not (Test-Path -LiteralPath $Work)) { throw 'run the user step first (elevated)' }
    $snapshot = Get-WhisperSnapshot $Hub
    if (-not $snapshot) {
        throw "the Whisper small.en model is not in the Hugging Face cache at $Hub. This step never downloads anything: put the model there first (spec/SPEC-calls.md, section 11.3), then run it again"
    }
    Write-Step "Whisper small.en: copying from the Hugging Face snapshot $(Split-Path -Leaf $snapshot)"
    $models = Join-Path $Work 'speech-models'
    Install-OwnerFolder $models
    $folder = Join-Path $models $WhisperDir
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    foreach ($name in $WhisperFiles.Keys) { Install-PinnedFile $snapshot $folder $name $WhisperFiles[$name] }
    Write-Step "Kokoro voice files: from $Voice (install-voice.ps1 puts them there)"
    foreach ($name in $KokoroFiles.Keys) { Install-PinnedFile $Voice $models $name $KokoroFiles[$name] }
    Write-Step 'the speech models are in place. Core checks them when it starts: if it is running, restart it (elevated: svc restart)'
}

function Get-ReleaseScript([string]$Builder, [string]$Sha, [string]$Owner) {
    # The builder and its arguments as one script, for a shell that reads it from stdin.
    $quoted = $Owner -replace "'", "''"
    "& {`n$Builder`n} -Sha '$Sha' -Owner '$quoted'"
}

function Publish-Release {
    # Takes the committed HEAD, hands it to ahmad through the shared folder, and has ahmad build it.
    if (-not (Test-Path -LiteralPath $WorkDir)) { throw 'run the user step first (elevated)' }
    $repo = Split-Path -Parent $PSScriptRoot
    $sha = [string](& git -C $repo rev-parse --verify HEAD)
    if ($LASTEXITCODE -ne 0 -or $sha -notmatch '^[0-9a-f]{40}$') { throw "unexpected HEAD '$sha'" }
    $builder = (& git -C $repo show "${sha}:ops/ahmad-release.ps1") -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'the committed HEAD has no ops/ahmad-release.ps1' }
    $inbox = Join-Path $WorkDir 'inbox'
    New-Item -ItemType Directory -Force -Path $inbox | Out-Null
    $archive = Join-Path $inbox "$sha.zip"
    Invoke-Tool 'git' @('-C', $repo, 'archive', '--format=zip', '-o', $archive, $sha)
    try {
        $script = Get-ReleaseScript $builder $sha $env:USERNAME
        $code = Invoke-Fed -Program $PowerShellExe -Arguments (Get-FedShellArgument) -InputBytes ([Text.Encoding]::UTF8.GetBytes($script)) -Password (Read-AhmadPassword)
        if ($code -ne 0) { throw 'deploy failed; the previous release is still live' }
    }
    finally { Remove-Item -LiteralPath $archive -ErrorAction SilentlyContinue }
    Write-Step "$($sha.Substring(0, 12)) is built. To start using it, elevated: svc restart"
}

function Invoke-AsAhmad([string]$CommandLine) {
    # %USERPROFILE% is expanded by the child, so it means ahmad's.
    $cmd = Join-Path $SystemDir 'cmd.exe'
    Invoke-Fed -Program $cmd -Arguments "/d /s /c `"$CommandLine`"" -Password (Read-AhmadPassword)
}

function Show-Usage {
    [Console]::WriteLine(@"
usage: ahmad-setup.ps1 <step> [action]

elevated, from the reviewed copy in Program Files:
  deps        install git and uv $UvVersion for every account
  user        create or check the '$AhmadUser' standard user and the shared work folder
  svc         <install|start|stop|restart|enable|disable|status> the '$TaskName' task

as yourself, from the repository:
  search      run SearXNG (pinned image) in Docker Desktop on 127.0.0.1:$SearxPort
  deploy      build the committed HEAD as a new release for $AhmadUser, then switch to it
  import-env  move keys from ~\.ahmad-staging\ahmad.env into $AhmadUser's ahmad.env, then destroy it
  calls       copy the speech models of two-way calls from your own folders into the shared work folder,
              each one checked against its pinned hash (nothing is downloaded)
  chats       sync recent Claude Code chats to agents\agent-coach\chats\claude-chats.md (keys hidden)
  logs        show the end of core's log
  doctor      run 'ahmad doctor' as $AhmadUser
"@)
}

function Invoke-Step([string]$Name, [string]$Verb) {
    if ($Name -eq 'help') { Show-Usage; return }
    if ($Name -in 'deps', 'user', 'svc') {
        Protect-Environment  # first: the checks below can load modules too
        $problem = Get-ReviewProblem $PSCommandPath
        if ($problem) { throw "run '$Name' from the reviewed copy in Program Files, not the working tree (README: Setup): $problem" }
        if (-not (Test-Elevated)) { throw "'$Name' needs an elevated PowerShell" }
    }
    elseif (Test-Elevated) { throw "'$Name' runs code from the repository: use a normal, not elevated, PowerShell" }

    switch ($Name) {
        'deps' { Install-Dependency }
        'user' { Install-User }
        'svc' { Invoke-Service $Verb }
        'search' { Install-Search }
        'deploy' { Publish-Release }
        'import-env' {
            Import-StagingFile -Path (Join-Path $env:USERPROFILE '.ahmad-staging\ahmad.env') -Importer {
                param([byte[]]$Data)
                $command = '/d /s /c ""%USERPROFILE%\app\.venv\Scripts\python.exe" -I -m ahmad.core.importenv"'
                Invoke-Fed -Program (Join-Path $SystemDir 'cmd.exe') -Arguments $command -InputBytes $Data -Password (Read-AhmadPassword)
            }
            Write-Step 'core reads ahmad.env when it starts: if it is running, restart it (elevated: svc restart)'
        }
        'calls' {
            Install-CallModel $WorkDir (Join-Path $env:USERPROFILE '.cache\huggingface\hub') (Join-Path $env:LOCALAPPDATA 'Ahmad\voice')
        }
        'chats' {
            $repo = Split-Path -Parent $PSScriptRoot
            $python = Join-Path $repo '.venv\Scripts\python.exe'
            if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }
            Invoke-Tool $python @('-X', 'utf8', '-m', 'ahmad.core.chats')
        }
        'logs' {
            $code = Invoke-AsAhmad 'powershell -NoProfile -Command "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Content -Tail 200 -Encoding UTF8 -LiteralPath (Join-Path $env:USERPROFILE ''.ahmad\core.log'')"'
            if ($code -ne 0) { throw 'could not read the log' }
        }
        'doctor' {
            $code = Invoke-AsAhmad '"%USERPROFILE%\app\.venv\Scripts\python.exe" -X utf8 -m ahmad.cli doctor'
            if ($code -ne 0) { exit $code }
        }
    }
}

# dot-sourcing (the tests do) only defines the functions
if ($MyInvocation.InvocationName -ne '.') { Invoke-Step $Step $Action }
