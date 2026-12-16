<#
.SYNOPSIS
  Starts everything that is not running yet: the database and server, the AI worker (in its own
  minimised window) and the desktop app. Safe to run again: what already runs is left alone, except
  a server started before its program files last changed, which is restarted.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\start_all.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\start_all.ps1 -Check      # report only, start nothing
  powershell -ExecutionPolicy Bypass -File tools\app\start_all.ps1 -NoWorker   # without the AI worker
  powershell -ExecutionPolicy Bypass -File tools\app\start_all.ps1 -NoClient   # server and worker only
#>
param([switch]$Check, [switch]$NoWorker, [switch]$NoClient)
. (Join-Path $PSScriptRoot 'common.ps1')
$ApiPort = $Defaults.ApiPort

function Test-WorkerRunning {
    return [bool](Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '-m\s+backend\.ai\.worker(\s|$)' })
}
# True when a server file is newer than the running server, so an update has not been loaded yet.
function Test-ServerOutdated {
    $listen = Get-NetTCPConnection -State Listen -LocalPort $ApiPort -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listen) { return $false }
    $proc = Get-Process -Id $listen.OwningProcess -ErrorAction SilentlyContinue
    if (-not $proc) { return $false }
    $newest = Get-ChildItem (Join-Path $Repo 'backend\api'), (Join-Path $Repo 'backend\core'), (Join-Path $Repo 'backend\sync') -Recurse -File -Filter '*.py' |
        Where-Object { $_.FullName -notmatch '\\tests\\' } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    return ($newest -and $newest.LastWriteTime -gt $proc.StartTime)
}
function Test-AppOpen { return [bool](Get-Process -Name 'mediamanager-desktop' -ErrorAction SilentlyContinue) }

if ($Check) {
    Write-Step 'Status'
    Write-Host ('    Server:      ' + $(if (-not (Test-ApiHealth $ApiPort)) { 'stopped' } elseif (Test-ServerOutdated) { "running on port $ApiPort, but older than the program files" } else { "running on port $ApiPort" }))
    Write-Host ('    AI worker:   ' + $(if (Test-WorkerRunning) { 'running' } else { 'stopped' }))
    Write-Host ('    Desktop app: ' + $(if (Test-AppOpen) { 'open' } else { 'closed' }))
    exit 0
}

# Server: launch.ps1 checks Docker, the database and the schema, and leaves a running server alone.
if ((Test-ApiHealth $ApiPort) -and (Test-ServerOutdated)) {
    Write-Step 'The server is older than the program files; restarting it'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'stop.ps1')
    for ($i = 0; $i -lt 20 -and (Test-PortInUse $ApiPort); $i++) { Start-Sleep -Seconds 1 }
    if (Test-PortInUse $ApiPort) { Write-Warn 'The old server could not be stopped; close it by hand and run this again.' }
}
if (Test-ApiHealth $ApiPort) {
    Write-Ok "Server already running on port $ApiPort"
} else {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'launch.ps1') -ServerOnly
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'The server did not start, so the worker and the app were not started.' }
}

# AI worker: optional, so a problem here never stops the app from opening.
if ($NoWorker) {
    Write-Ok 'AI worker skipped'
} elseif (Test-WorkerRunning) {
    Write-Ok 'AI worker already running'
} else {
    Write-Step 'Starting the AI worker in its own window (Ctrl+C there stops it)'
    # Without a saved token the worker asks for the admin account, so its window must be seen.
    $style = 'Minimized'
    if (-not (Test-Path (Join-Path $SecretsDir 'worker-token.txt'))) {
        $style = 'Normal'
        Write-Warn 'First run: enter the admin account in the worker window.'
    }
    $window = Start-Process -FilePath (Join-Path $Repo 'worker_start.bat') -WorkingDirectory $Repo -WindowStyle $style -PassThru
    if ($style -eq 'Minimized') {
        $up = $false
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Seconds 1
            if (Test-WorkerRunning) { $up = $true; break }
            if ($window.HasExited) { break }
        }
        if ($up) { Write-Ok 'AI worker started' }
        else { Write-Warn 'The AI worker did not start; its window shows why. The app works without it.' }
    }
}

# Desktop app
if ($NoClient) { Write-Ok 'Desktop app skipped'; exit 0 }
if (Test-AppOpen) {
    # Nothing new would appear on screen, so bring the open window to the front and say so.
    Write-Ok 'The desktop app is already open; showing its window'
    $open = Get-Process -Name 'mediamanager-desktop' -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($open) { [void](New-Object -ComObject WScript.Shell).AppActivate($open.Id) }
    Write-Host '    If it was opened while the server was stopped, sign in again or close and reopen it.'
    Start-Sleep -Seconds 5
    exit 0
}
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'client_start.ps1')
exit $LASTEXITCODE
