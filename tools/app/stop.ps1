<#
.SYNOPSIS
  Stops the Family Photos server started by launch.ps1. The database container keeps running
  (it is small); add -Database to stop it too.
#>
param([string]$Container, [switch]$Database)
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not $Container) { $Container = $Defaults.Container }

if (Test-Path $PidFile) {
    $id = [int](Get-Content $PidFile)
    $p = Get-Process -Id $id -ErrorAction SilentlyContinue
    # Only stop it if it is still our Python server, not a reused process id.
    if ($p -and $p.Path -eq $Python) {
        Stop-Process -Id $id
        Write-Ok "Server stopped (process $id)"
    } else {
        Write-Ok 'Server was not running'
    }
    Remove-Item $PidFile -Force
} else {
    Write-Ok 'No server started by launch.ps1'
}
if ($Database) {
    Invoke-Quiet docker @('stop', $Container) | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Ok "Database container '$Container' stopped" }
}
