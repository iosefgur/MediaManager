<#
.SYNOPSIS
  Reads the dates of already scanned photos again (after a change to the date rules). Dates set
  by people are never changed. The running server does the work; this only queues it.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\redate.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\redate.ps1 -All   # every photo, not only automatic dates
#>
param([string]$Container, [int]$DbPort, [string]$DbName, [switch]$All)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters
Assert-Docker
Start-Database $S.Container $S.DbPort
Set-AppEnvironment $S
Set-Location $Repo
$extra = @(); if ($All) { $extra += '--all' }
& $Python -m backend.sync.redate @extra
exit $LASTEXITCODE
