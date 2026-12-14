<#
.SYNOPSIS
  Scans the photo library once and makes previews, printing counts only. The server does the same
  every 6 hours by itself; use this for the first scan or after big changes on the NAS.
  Reads the NAS only; writes nothing there.
#>
param(
    [string]$LibraryRoot, [string]$OutputRoot, [string]$AppDataDir,
    [string]$Container, [int]$DbPort, [string]$DbName, [int]$ApiPort
)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters

Assert-Docker
Start-Database $S.Container $S.DbPort
Set-AppEnvironment $S
Set-Location $Repo
Update-Schema $S.Container $S.DbName
if (-not (Test-Library $S.LibraryRoot)) { Stop-WithError 'The photo library cannot be reached.' }
if (Test-ApiHealth $S.ApiPort) {
    Write-Warn 'The server is running; it will share the work. The scan still runs here.'
}
Write-Step 'Scanning (the first scan reads every photo once and takes hours; it can be stopped with Ctrl+C and resumed)'
& $Python -m backend.core.cli scan --wait
exit $LASTEXITCODE
