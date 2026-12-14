<#
.SYNOPSIS
  Installs or updates Family Photos on this PC. Safe to run again: it only adds what is missing
  and applies new database changes after a backup.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\install.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\install.ps1 -BuildApp
  powershell -ExecutionPolicy Bypass -File tools\app\install.ps1 -ResetDatabase

  Photos are read from the NAS and never changed. Everything the app creates stays on this PC
  under DataDir\private (config.local.psd1, default D:\MediaManagerData).
#>
param(
    [string]$LibraryRoot, [string]$OutputRoot, [string]$AppDataDir,
    [string]$Container, [int]$DbPort, [string]$DbName, [int]$ApiPort,
    [string]$AdminName,       # create the admin account with this user name if there is none
    [switch]$BuildApp,        # build the desktop app from source and run its installer
    [switch]$ResetDatabase,   # delete and recreate the app's database (never touches photos)
    [switch]$SkipPython       # do not install or update Python packages
)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters

Write-Host 'Family Photos - install / update' -ForegroundColor White
Write-Host "  Photos (read-only): $($S.LibraryRoot)"
Write-Host "  Created files:      $($S.OutputRoot)"
Write-Host "  Database:           $($S.DbName) in container $($S.Container), port $($S.DbPort)"

# 1. Prerequisites ------------------------------------------------------------------------------
Write-Step 'Checking prerequisites'
Assert-Docker
Write-Ok 'Docker is running'
$py312 = & py -3.12 -c "import sys; print(sys.version.split()[0])" 2>$null
if ($LASTEXITCODE -ne 0) { Stop-WithError 'Python 3.12 is missing. Install it from python.org (64-bit), then run this again.' }
Write-Ok "Python $py312"
$wv = Get-ItemProperty 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' -ErrorAction SilentlyContinue
if ($wv) { Write-Ok "WebView2 $($wv.pv)" } else { Write-Warn 'WebView2 runtime not found; the app installer will add it.' }
if (Test-Library $S.LibraryRoot) { Write-Ok 'The photo library answers' }
else { Write-Warn 'The photo library cannot be reached now. Install continues; check the NAS before launching.' }

# 2. Folders and secrets ------------------------------------------------------------------------
Write-Step 'Preparing local folders'
New-Item -ItemType Directory -Force $S.OutputRoot, $S.AppDataDir | Out-Null
New-DbPassword
Write-Ok 'Folders ready'

# 3. Python environment -------------------------------------------------------------------------
if (-not $SkipPython) {
    Write-Step "Python packages in $Venv"
    if (-not (Test-Path $Python)) {
        & py -3.12 -m venv $Venv
        if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not create the Python environment.' }
    }
    # The backend runs from the repository, so install its dependencies only (pyproject.toml).
    $req = Join-Path $env:TEMP 'mm-requirements.txt'
    & $Python -c "import tomllib,sys; p=tomllib.load(open(sys.argv[1],'rb'))['project']; print('\n'.join(p['dependencies']+p['optional-dependencies']['binary']))" (Join-Path $Repo 'backend\pyproject.toml') | Set-Content -Encoding ascii $req
    & $Python -m pip install --quiet --disable-pip-version-check --upgrade pip
    & $Python -m pip install --quiet --disable-pip-version-check --upgrade -r $req
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Installing Python packages failed (see the messages above).' }
    Remove-Item $req -Force
    Write-Ok 'Python packages up to date'
}

# 4. Database -----------------------------------------------------------------------------------
Start-Database $S.Container $S.DbPort -Create
if ($ResetDatabase -and (Test-DatabaseExists $S.Container $S.DbName)) {
    Write-Warn "This deletes the app's database '$($S.DbName)': accounts, tags, sets and history. Photos are not touched."
    $answer = Read-Host "Type the database name to confirm"
    if ($answer -ne $S.DbName) { Stop-WithError 'Not confirmed; nothing was deleted.' }
    Backup-Database $S.Container $S.DbName
    Invoke-Sql $S.Container 'postgres' "DROP DATABASE `"$($S.DbName)`" WITH (FORCE)" | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not delete the database.' }
    Write-Ok 'Database deleted (a backup was kept)'
}
if (-not (Test-DatabaseExists $S.Container $S.DbName)) {
    Invoke-Sql $S.Container 'postgres' "CREATE DATABASE `"$($S.DbName)`"" | Out-Null
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Could not create the database.' }
    Write-Ok "Created database $($S.DbName)"
}
Set-AppEnvironment $S
Set-Location $Repo
Update-Schema $S.Container $S.DbName

# 5. Admin account ------------------------------------------------------------------------------
$admins = Invoke-Sql $S.Container $S.DbName "SELECT count(*) FROM users WHERE role = 'admin' AND is_active"
if ("$admins".Trim() -eq '0') {
    Write-Step 'Creating the admin account'
    if (-not $AdminName) { $AdminName = Read-Host 'Admin user name (letters, digits, . _ -)' }
    & $Python -m backend.core.cli create-admin --username $AdminName
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Creating the admin account failed.' }
} else { Write-Ok 'Admin account exists' }

# 6. Desktop app --------------------------------------------------------------------------------
if ($BuildApp) {
    Write-Step 'Building the desktop app (several minutes)'
    Push-Location (Join-Path $Repo 'frontend')
    & npm ci --no-audit --no-fund
    if ($LASTEXITCODE -eq 0) { & npx tauri build }
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { Stop-WithError 'Building the app failed. If the message says "Access is denied", close the running app and try again.' }
    $setup = Get-ChildItem (Join-Path $Repo 'frontend\src-tauri\target\release\bundle\nsis') -Filter '*-setup.exe' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($setup) {
        Write-Step 'Running the app installer'
        Start-Process $setup.FullName -Wait
    }
}
$app = Find-DesktopApp
if ($app) { Write-Ok "Desktop app: $app" } else { Write-Warn 'No desktop app found. Run again with -BuildApp.' }

Write-Host ''
Write-Host 'Done. Start everything with:' -ForegroundColor Green
Write-Host '  powershell -ExecutionPolicy Bypass -File tools\app\launch.ps1'
Write-Host 'The first scan of the NAS reads every photo once and takes several hours; the app is usable meanwhile.'
