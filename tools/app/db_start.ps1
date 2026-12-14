<#
.SYNOPSIS
  Starts only the database: Docker, the database container, and new database changes (after a
  backup). Prints the connection details without the password.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\db_start.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\db_start.ps1 -NoMigrate   # leave the schema alone
#>
param(
    [string]$Container, [int]$DbPort, [string]$DbName,
    [switch]$NoMigrate
)
. (Join-Path $PSScriptRoot 'common.ps1')
$S = Get-Settings $PSBoundParameters

Assert-Docker
Start-Database $S.Container $S.DbPort
if (-not (Test-DatabaseExists $S.Container $S.DbName)) { Stop-WithError "Database '$($S.DbName)' is missing. Run tools\app\install.ps1." }

if ($NoMigrate) {
    $m = Get-MigrationState $S.Container $S.DbName
    Write-Ok "Schema not checked for changes: $($m.Applied) applied, $($m.Pending.Count) new"
} else {
    if (-not (Test-Path $Python)) { Stop-WithError 'The app is not installed. Run tools\app\install.ps1 first.' }
    Set-AppEnvironment $S
    Set-Location $Repo
    Update-Schema $S.Container $S.DbName
}

Write-Host ''
Write-Host "Database running: host 127.0.0.1, port $($S.DbPort), database $($S.DbName), user postgres" -ForegroundColor Green
Write-Host "  Password file: $PasswordFile"
Write-Host '  Stop it with: tools\app\stop.ps1 -Database'
