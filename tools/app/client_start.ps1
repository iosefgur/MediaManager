<#
.SYNOPSIS
  Opens only the desktop app. The server must already run (tools\app\launch.ps1 -ServerOnly);
  this script never starts or stops the server or the database.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\client_start.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\client_start.ps1 -Dev   # run from source, live reload
#>
param([int]$ApiPort, [switch]$Dev)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters

if (Test-ApiHealth $S.ApiPort) {
    Write-Ok "Server answers on port $($S.ApiPort)"
} else {
    Assert-PortFree $S.ApiPort
    Write-Warn "No server answers on port $($S.ApiPort). Start it first with server_start.bat"
}

if ($Dev) {
    Write-Step 'Running the desktop app from source (first build takes a few minutes; Ctrl+C stops it)'
    Write-Host "    Sign in with server address http://127.0.0.1:$($S.ApiPort)"
    Push-Location (Join-Path $Repo 'frontend')
    if (-not (Test-Path 'node_modules')) { & npm ci --no-audit --no-fund }
    & npm run tauri dev
    $code = $LASTEXITCODE
    Pop-Location
    exit $code
}

$app = Find-DesktopApp
if (-not $app) { Stop-WithError 'No desktop app found. Run tools\app\install.ps1 -BuildApp, or use -Dev.' }
Write-Step 'Opening the desktop app'
Write-Host "    $app"
Write-Host "    Sign in with server address http://127.0.0.1:$($S.ApiPort)"
Start-Process -FilePath $app | Out-Null
