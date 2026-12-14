<#
.SYNOPSIS
  Starts Family Photos: checks Docker and the database, applies new database changes (after a
  backup), starts the server in the background and opens the desktop app.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\launch.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\launch.ps1 -Check        # report only
  powershell -ExecutionPolicy Bypass -File tools\app\launch.ps1 -ServerOnly   # no desktop app
  powershell -ExecutionPolicy Bypass -File tools\app\launch.ps1 -KeepServer   # leave it running after the app closes
#>
param(
    [string]$LibraryRoot, [string]$OutputRoot, [string]$AppDataDir,
    [string]$Container, [int]$DbPort, [string]$DbName, [int]$ApiPort,
    [switch]$Check, [switch]$ServerOnly, [switch]$KeepServer
)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters

if (-not (Test-Path $Python)) { Stop-WithError 'The app is not installed. Run tools\app\install.ps1 first.' }
Assert-Docker
Start-Database $S.Container $S.DbPort
if (-not (Test-DatabaseExists $S.Container $S.DbName)) { Stop-WithError "Database '$($S.DbName)' is missing. Run tools\app\install.ps1." }
Set-AppEnvironment $S
Set-Location $Repo

if ($Check) {
    Write-Step 'Status'
    $m = Get-MigrationState $S.Container $S.DbName
    Write-Host "    Migrations applied: $($m.Applied), new: $($m.Pending.Count), changed: $($m.Changed.Count + $m.Missing.Count)"
    Write-Host ("    Photo library:      " + $(if (Test-Library $S.LibraryRoot) { 'reachable' } else { 'NOT reachable' }))
    Write-Host ("    Server:             " + $(if (Test-ApiHealth $S.ApiPort) { "running on port $($S.ApiPort)" } else { 'stopped' }))
    $counts = Invoke-Sql $S.Container $S.DbName "SELECT (SELECT count(*) FROM assets) || ' photos, ' || (SELECT count(*) FROM jobs WHERE status IN ('queued','running')) || ' jobs waiting'"
    if ($LASTEXITCODE -eq 0) { Write-Host "    Database:           $counts" }
    $app = Find-DesktopApp
    Write-Host ("    Desktop app:        " + $(if ($app) { $app } else { 'not found' }))
    exit 0
}

Update-Schema $S.Container $S.DbName
if (-not (Test-Library $S.LibraryRoot)) {
    Write-Warn 'The photo library cannot be reached. The app opens, but photos not yet previewed will not show until the NAS is back.'
}

# Server ----------------------------------------------------------------------------------------
$startedServer = $false
if (Test-ApiHealth $S.ApiPort) {
    Write-Ok "Server already running on port $($S.ApiPort)"
} else {
    Assert-PortFree $S.ApiPort
    Write-Step "Starting the server on 127.0.0.1:$($S.ApiPort)"
    $logDir = Join-Path $S.AppDataDir 'logs'
    $proc = Start-Process -FilePath $Python -ArgumentList '-m', 'backend.core.cli', 'serve', '--no-migrate' `
        -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir 'server.out.log') -RedirectStandardError (Join-Path $logDir 'server.err.log')
    Set-Content -Path $PidFile -Value $proc.Id -Encoding ascii
    $startedServer = $true
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        if ($proc.HasExited) { break }
        if (Test-ApiHealth $S.ApiPort) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) {
        Write-Warn "Last lines of $logDir\server.err.log:"
        Get-Content (Join-Path $logDir 'server.err.log') -Tail 15 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "    $_" }
        Stop-WithError 'The server did not start.'
    }
    Write-Ok "Server running (process $($proc.Id)); logs in $logDir"
}

if ($ServerOnly) { Write-Host "Server address for the app: http://127.0.0.1:$($S.ApiPort)"; exit 0 }

# Desktop app -----------------------------------------------------------------------------------
$app = Find-DesktopApp
if (-not $app) { Stop-WithError 'No desktop app found. Run tools\app\install.ps1 -BuildApp.' }
Write-Step 'Opening the desktop app'
Write-Host "    Sign in with server address http://127.0.0.1:$($S.ApiPort)"
$ui = Start-Process -FilePath $app -PassThru
if ($startedServer -and -not $KeepServer) {
    Write-Host '    The server stops when you close the app (use -KeepServer to keep it running).'
    $ui.WaitForExit()
    & (Join-Path $PSScriptRoot 'stop.ps1')
}
