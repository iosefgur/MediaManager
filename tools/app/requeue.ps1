<#
.SYNOPSIS
  Queues jobs that are missing: previews that failed while the NAS could not be reached, and the
  AI jobs (faces, search) of photos that already have previews. Database only; reads nothing on the NAS.
  Run it while the server is running, so the server does the work.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\requeue.ps1 -DryRun   # counts only
  powershell -ExecutionPolicy Bypass -File tools\app\requeue.ps1
#>
param(
    [switch]$DryRun,
    [string]$LibraryRoot, [string]$OutputRoot, [string]$AppDataDir,
    [string]$Container, [int]$DbPort, [string]$DbName, [int]$ApiPort
)
. (Join-Path $PSScriptRoot 'common.ps1')
$Bound = @{}
foreach ($k in $PSBoundParameters.Keys) { if ($k -ne 'DryRun') { $Bound[$k] = $PSBoundParameters[$k] } }
$S = Get-Settings $Bound

Assert-Docker
Start-Database $S.Container $S.DbPort
Set-AppEnvironment $S
Set-Location $Repo
if (-not (Test-ApiHealth $S.ApiPort)) { Write-Warn 'The server is not running; the jobs wait in the queue until it starts.' }
$cliArgs = @('-m', 'backend.core.cli', 'requeue')
if ($DryRun) { $cliArgs += '--dry-run'; Write-Step 'Counting jobs that would be queued (nothing is changed)' }
else { Write-Step 'Queueing missing jobs' }
& $Python @cliArgs
exit $LASTEXITCODE
