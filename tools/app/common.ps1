# Shared settings and helpers for install.ps1, launch.ps1, scan.ps1 and stop.ps1.
# Windows PowerShell 5.1. Prints counts and states only, never photo names or paths inside the library.

$ErrorActionPreference = 'Continue'   # native tools report through $LASTEXITCODE
Set-StrictMode -Version 2

$Repo    = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

# Local settings: config.local.psd1 in the repository root (git ignores it; see config.example.psd1).
$ConfigFile = Join-Path $Repo 'config.local.psd1'
$Config = @{}
if (Test-Path -LiteralPath $ConfigFile) { $Config = Import-PowerShellDataFile -Path $ConfigFile }
function Get-ConfigValue([string]$Name, $Fallback) {
    if ($Config.ContainsKey($Name) -and $Config[$Name]) { return $Config[$Name] }
    return $Fallback
}

$DataDir = Get-ConfigValue 'DataDir' 'D:\MediaManagerData'
$Private = Join-Path $DataDir 'private'

# Defaults. Every script accepts the same names as parameters to override them.
$Defaults = @{
    LibraryRoot = (Get-ConfigValue 'LibraryRoot' $env:MM_LIBRARY_ROOT)                  # read-only source
    OutputRoot  = (Get-ConfigValue 'OutputRoot' (Join-Path $Private 'local-output'))   # everything the app creates beside photos
    AppDataDir  = (Get-ConfigValue 'AppDataDir' (Join-Path $Private 'appdata-nas'))    # previews, map file, logs
    Container   = (Get-ConfigValue 'Container' 'mm-db')
    DbPort      = [int](Get-ConfigValue 'DbPort' 55440)
    DbName      = (Get-ConfigValue 'DbName' 'mm_family')
    ApiPort     = [int](Get-ConfigValue 'ApiPort' 8775)
    Ffmpeg      = (Get-ConfigValue 'FfmpegPath' (Join-Path $DataDir 'tools\ffmpeg\bin\ffmpeg.exe'))     # poster frames of videos
    Ffprobe     = (Get-ConfigValue 'FfprobePath' (Join-Path $DataDir 'tools\ffmpeg\bin\ffprobe.exe'))   # metadata of videos
    VideoTimezone = (Get-ConfigValue 'VideoTimezone' '')                                                    # IANA name; empty: this PC's zone
}
$Image      = 'pgvector/pgvector:pg16'
$Venv       = Join-Path $DataDir 'venv-app'
$Python     = Join-Path $Venv 'Scripts\python.exe'
$SecretsDir = Join-Path $Private 'secrets'
$PasswordFile = Join-Path $SecretsDir 'db-password.txt'
$BackupDir  = Join-Path $Private 'db-backups'

function Get-Setting([hashtable]$Bound, [string]$Name) {
    if ($Bound.ContainsKey($Name) -and $Bound[$Name]) { return $Bound[$Name] }
    return $Defaults[$Name]
}

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "    $Text" -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "    $Text" -ForegroundColor Yellow }
function Stop-WithError([string]$Text) {
    Write-Host "ERROR: $Text" -ForegroundColor Red
    exit 1
}

# Runs a native command quietly; returns its stdout lines and leaves $LASTEXITCODE set.
function Invoke-Quiet([string]$Exe, [string[]]$Arguments) {
    $out = & $Exe @Arguments 2>$null
    return $out
}

# ---------------------------------------------------------------- Docker and PostgreSQL

function Assert-Docker {
    Invoke-Quiet docker @('info', '--format', '{{.ServerVersion}}') | Out-Null
    if ($LASTEXITCODE -eq 0) { return }
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $desktop)) { Stop-WithError 'Docker is not running and Docker Desktop was not found. Install Docker Desktop first.' }
    Write-Warn 'Docker is not running; starting Docker Desktop (this can take a minute)...'
    Start-Process $desktop | Out-Null
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 2
        Invoke-Quiet docker @('info', '--format', '{{.ServerVersion}}') | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
    }
    Stop-WithError 'Docker did not start within 3 minutes.'
}

function Get-ContainerState([string]$Name) {
    $state = Invoke-Quiet docker @('ps', '-a', '--filter', "name=^/$Name$", '--format', '{{.State}}')
    if ($LASTEXITCODE -ne 0 -or -not $state) { return 'missing' }
    return ([string]$state).Trim()
}

function Get-DbPassword {
    if (-not (Test-Path $PasswordFile)) { Stop-WithError "No database password at $PasswordFile. Run tools\app\install.ps1 first." }
    return (Get-Content -Raw $PasswordFile).Trim()
}

function New-DbPassword {
    if (Test-Path $PasswordFile) { return }
    New-Item -ItemType Directory -Force $SecretsDir | Out-Null
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $pw = ([Convert]::ToBase64String($bytes)) -replace '[+/=]', 'x'
    Set-Content -Path $PasswordFile -Value $pw -Encoding ascii -NoNewline
    # Only the current user may read it.
    & icacls $PasswordFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
    Write-Ok "Created a database password in $PasswordFile"
}

function Start-Database([string]$Container, [int]$DbPort, [switch]$Create) {
    $state = Get-ContainerState $Container
    if ($state -eq 'missing') {
        if (-not $Create) { Stop-WithError "Database container '$Container' does not exist. Run tools\app\install.ps1 first." }
        $pw = Get-DbPassword
        Write-Step "Creating database container '$Container' (port 127.0.0.1:$DbPort, volume '$Container')"
        Invoke-Quiet docker @('run', '-d', '--name', $Container, '--restart', 'unless-stopped',
            '-e', "POSTGRES_PASSWORD=$pw", '-v', "${Container}:/var/lib/postgresql/data",
            '-p', "127.0.0.1:${DbPort}:5432", $Image) | Out-Null
        if ($LASTEXITCODE -ne 0) { Stop-WithError "docker run failed (is port $DbPort free?)." }
    } elseif ($state -ne 'running') {
        Write-Step "Starting database container '$Container'"
        Invoke-Quiet docker @('start', $Container) | Out-Null
        if ($LASTEXITCODE -ne 0) { Stop-WithError "Could not start '$Container'." }
    }
    for ($i = 0; $i -lt 60; $i++) {
        Invoke-Quiet docker @('exec', $Container, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres', '-q') | Out-Null
        if ($LASTEXITCODE -eq 0) { Write-Ok 'Database server is ready'; return }
        Start-Sleep -Seconds 1
    }
    Stop-WithError 'The database server did not become ready within 60 seconds.'
}

function Invoke-Sql([string]$Container, [string]$Db, [string]$Sql) {
    return Invoke-Quiet docker @('exec', $Container, 'psql', '-U', 'postgres', '-d', $Db, '-v', 'ON_ERROR_STOP=1', '-tAc', $Sql)
}

function Test-DatabaseExists([string]$Container, [string]$Db) {
    $r = Invoke-Sql $Container 'postgres' "SELECT 1 FROM pg_database WHERE datname = '$Db'"
    return ($LASTEXITCODE -eq 0 -and "$r".Trim() -eq '1')
}

# ---------------------------------------------------------------- Migrations

function Get-FileSha([string]$Path) {
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $text = [System.Text.Encoding]::GetEncoding(28591).GetString($bytes) -replace "`r`n", "`n"
    $norm = [System.Text.Encoding]::GetEncoding(28591).GetBytes($text)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    return (($sha.ComputeHash($norm) | ForEach-Object { $_.ToString('x2') }) -join '')
}

# Returns @{ Pending = [names]; Changed = [names]; Missing = [names]; Applied = n }
function Get-MigrationState([string]$Container, [string]$Db) {
    $files = @{}
    Get-ChildItem (Join-Path $Repo 'db\migrations') -Filter '*.sql' |
        Where-Object { $_.Name -match '^\d{4}_[a-z0-9_]+\.sql$' } |
        ForEach-Object { $files[$_.BaseName] = $_.FullName }
    $applied = @{}
    $exists = Invoke-Sql $Container $Db "SELECT to_regclass('public.schema_migrations') IS NOT NULL"
    if ("$exists".Trim() -eq 't') {
        foreach ($line in (Invoke-Sql $Container $Db 'SELECT version, sha256 FROM schema_migrations')) {
            if ($line) { $v, $s = $line.Split('|'); $applied[$v] = $s }
        }
    }
    $state = @{ Pending = @(); Changed = @(); Missing = @(); Applied = $applied.Count }
    foreach ($v in ($files.Keys | Sort-Object)) {
        if (-not $applied.ContainsKey($v)) { $state.Pending += $v }
        elseif ((Get-FileSha $files[$v]) -ne $applied[$v]) { $state.Changed += $v }
    }
    foreach ($v in $applied.Keys) { if (-not $files.ContainsKey($v)) { $state.Missing += $v } }
    return $state
}

function Backup-Database([string]$Container, [string]$Db) {
    New-Item -ItemType Directory -Force $BackupDir | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $file = Join-Path $BackupDir "$Db-$stamp.dump"
    Write-Warn 'Backing up the database first. This can take a few minutes; please keep this window open.'
    Invoke-Quiet docker @('exec', $Container, 'pg_dump', '-U', 'postgres', '-Fc', '-f', "/tmp/$Db.dump", $Db) | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Database backup failed; nothing was changed.' }
    Invoke-Quiet docker @('cp', "${Container}:/tmp/$Db.dump", $file) | Out-Null
    Invoke-Quiet docker @('exec', $Container, 'rm', '-f', "/tmp/$Db.dump") | Out-Null
    # Keep the newest 10 backups.
    Get-ChildItem $BackupDir -Filter "$Db-*.dump" | Sort-Object Name -Descending | Select-Object -Skip 10 | Remove-Item -Force
    Write-Ok "Backed up the database to $file"
}

# Checks the schema and applies new migrations (after a backup). Stops on changed migrations.
function Update-Schema([string]$Container, [string]$Db) {
    Write-Step 'Checking the database schema'
    $s = Get-MigrationState $Container $Db
    if ($s.Changed.Count -or $s.Missing.Count) {
        Write-Warn ("Changed after they were applied: " + (($s.Changed + $s.Missing) -join ', '))
        Stop-WithError "The database was made with an older development version of the schema. Run: tools\app\install.ps1 -ResetDatabase (deletes the app's database only, never photos)."
    }
    if (-not $s.Pending.Count) { Write-Ok "Up to date ($($s.Applied) migrations)"; return }
    Write-Ok ("New migrations: " + ($s.Pending -join ', '))
    if ($s.Applied) { Backup-Database $Container $Db }
    & $Python -m backend.core.cli migrate
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Migration failed. The backup above can be restored with pg_restore.' }
}

# ---------------------------------------------------------------- App environment

function Set-AppEnvironment([hashtable]$S) {
    if (-not $S.LibraryRoot) {
        Stop-WithError "No photo library is set. Copy config.example.psd1 to config.local.psd1 and set LibraryRoot (or pass -LibraryRoot)."
    }
    $pw = Get-DbPassword
    $env:MM_DATABASE_URL       = "postgresql://postgres:$pw@127.0.0.1:$($S.DbPort)/$($S.DbName)"
    $env:MM_LIBRARY_ROOT       = $S.LibraryRoot
    $env:MM_LIBRARY_WRITABLE   = 'false'          # the NAS is read-only until a backup is confirmed
    $env:MM_OUTPUT_ROOT        = $S.OutputRoot     # local folder for everything the app creates
    $env:MM_DATA_DIR           = $S.AppDataDir
    $env:MM_HOST               = '127.0.0.1'
    $env:MM_PORT               = "$($S.ApiPort)"
    $env:MM_WATCH_ENABLED      = 'false'           # a network share; the scheduled scan decides
    $env:MM_SCAN_SCHEDULE_ENABLED = 'true'
    $env:MM_SCAN_INTERVAL_DAYS = '7'
    $env:MM_ENQUEUE_AI_JOBS    = 'true'            # after previews: faces and search jobs for the AI worker
    $env:MM_FFMPEG             = $S.Ffmpeg         # videos: poster frames (the server checks it at start)
    $env:MM_FFPROBE            = $S.Ffprobe        # videos: duration, size, dates and places stored in the file
    if ($S.VideoTimezone) { $env:MM_VIDEO_TIMEZONE = $S.VideoTimezone } else { Remove-Item Env:\MM_VIDEO_TIMEZONE -ErrorAction SilentlyContinue }
    $env:PYTHONIOENCODING      = 'utf-8'
    New-Item -ItemType Directory -Force $S.OutputRoot, $S.AppDataDir, (Join-Path $S.AppDataDir 'logs') | Out-Null
}

function Get-Settings([hashtable]$Bound) {
    $S = @{}
    foreach ($k in $Defaults.Keys) { $S[$k] = Get-Setting $Bound $k }
    return $S
}

function Test-Library([string]$Root) {
    # Only checks that the folder answers; lists nothing.
    if (-not $Root) { return $false }
    return (Test-Path -LiteralPath $Root -PathType Container)
}

function Test-ApiHealth([int]$Port) {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 3
        return ($r.status -eq 'ok')
    } catch { return $false }
}

# True when something listens on the port (ours or another program's).
function Test-PortInUse([int]$Port) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

# Stops when another program (not the Family Photos server) holds the port.
function Assert-PortFree([int]$Port) {
    if ((Test-PortInUse $Port) -and -not (Test-ApiHealth $Port)) {
        Stop-WithError "Port $Port is used by another program, not the Family Photos server. Close that program or pass -ApiPort <free port>."
    }
}

function Find-DesktopApp {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Family Photos\mediamanager-desktop.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Family Photos\mediamanager-desktop.exe'),
        (Join-Path $env:ProgramFiles 'Family Photos\mediamanager-desktop.exe'),
        (Join-Path $Repo 'frontend\src-tauri\target\release\mediamanager-desktop.exe'),
        (Join-Path $Repo 'frontend\src-tauri\target\debug\mediamanager-desktop.exe')
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    return $null
}

$PidFile = Join-Path $Private 'server.pid'
