# Start the photo server on this PC, using the working photo set copied to D:.
# Reachable only from this PC (127.0.0.1). The photo copies are never changed.
# First time only, create your account (you will be asked for a password):
#   powershell -ExecutionPolicy Bypass -File tools\devset\start-server.ps1 -CreateAdmin yourname
# Then, every time:
#   powershell -ExecutionPolicy Bypass -File tools\devset\start-server.ps1
param([string]$CreateAdmin)

$env:MM_DATABASE_URL  = 'postgresql://postgres:dev@127.0.0.1:55439/mm_devset'
$env:MM_LIBRARY_ROOT  = 'D:\MediaManagerData\private\library'
$env:MM_DATA_DIR      = 'D:\MediaManagerData\private\appdata'
$env:MM_HOST          = '127.0.0.1'
$env:MM_PORT          = '8775'
$env:MM_LIBRARY_WRITABLE = 'false'
$env:MM_WATCH_ENABLED = 'false'
$env:MM_ENQUEUE_AI_JOBS = 'false'
$env:PYTHONIOENCODING = 'utf-8'
$python = 'D:\MediaManagerData\venv-app\Scripts\python.exe'

Set-Location (Join-Path $PSScriptRoot '..\..')
docker start mm-dev-db | Out-Null
& $python -m backend.core.cli migrate
if ($CreateAdmin) {
    & $python -m backend.core.cli create-admin --username $CreateAdmin
    exit $LASTEXITCODE
}
Write-Host 'Server: http://127.0.0.1:8775  (press Ctrl+C to stop)'
& $python -m backend.core.cli serve
