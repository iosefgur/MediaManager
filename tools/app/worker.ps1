<#
.SYNOPSIS
  Starts the AI worker (search embeddings and faces) on this PC, in this window.

  The first time, it asks for the admin account once, registers a worker named after this PC and
  keeps its token in D:\MediaManagerData\private\secrets\worker-token.txt (readable only by you).
  The server must be running (server_start.bat). Ctrl+C once: finish the current photo and stop.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\app\worker.ps1
  powershell -ExecutionPolicy Bypass -File tools\app\worker.ps1 -Threads 4
  powershell -ExecutionPolicy Bypass -File tools\app\worker.ps1 -NewToken   # register again
#>
param([int]$ApiPort, [int]$Threads = 2, [string]$ModelDir, [switch]$NewToken)
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $ApiPort) { $ApiPort = $Defaults.ApiPort }
if (-not $ModelDir) { $ModelDir = Join-Path $DataDir 'models' }
$WorkerPython = Join-Path $DataDir 'venv-worker\Scripts\python.exe'
$TokenFile    = Join-Path $SecretsDir 'worker-token.txt'
$Server       = "http://127.0.0.1:$ApiPort"
$Api          = "$Server/api/v1"   # the worker program adds /api/v1 itself; these setup calls need it here

if (-not (Test-Path $WorkerPython)) {
    Stop-WithError "No worker environment at $WorkerPython. Create it with: python -m venv $DataDir\venv-worker, then pip install -r backend\ai\worker\requirements.txt"
}
foreach ($f in 'buffalo_l\detection\model.onnx', 'buffalo_l\recognition\model.onnx',
               'siglip2\onnx\vision_model.onnx', 'siglip2\onnx\text_model.onnx', 'siglip2\tokenizer.json') {
    if (-not (Test-Path (Join-Path $ModelDir $f))) {
        Stop-WithError "Model file missing: $ModelDir\$f (download with: python -m backend.ai.worker.fetch_models, MM_MODEL_DIR=$ModelDir)"
    }
}
if (-not (Test-ApiHealth $ApiPort)) { Stop-WithError "The server is not running on port $ApiPort. Start it with server_start.bat first." }

# Token -----------------------------------------------------------------------------------------
if ($NewToken -or -not (Test-Path $TokenFile)) {
    Write-Step 'Registering this PC as an AI worker (needs the admin account once)'
    $user = Read-Host '    Admin user name'
    $secure = Read-Host '    Admin password' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $body = @{ username = $user; password = $plain; client_name = "Worker setup on $env:COMPUTERNAME" } | ConvertTo-Json
    $plain = $null
    try {
        $session = Invoke-RestMethod -Method Post -Uri "$Api/auth/login" -ContentType 'application/json' -Body $body
    } catch {
        Stop-WithError "Sign-in failed: $($_.Exception.Message)"
    }
    $auth = @{ Authorization = "Bearer $($session.token)" }
    $name = "$env:COMPUTERNAME-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
    try {
        $created = Invoke-RestMethod -Method Post -Uri "$Api/workers" -Headers $auth -ContentType 'application/json' -Body (@{ name = $name } | ConvertTo-Json)
    } catch {
        Stop-WithError "Could not register the worker: $($_.Exception.Message)"
    } finally {
        try { Invoke-RestMethod -Method Post -Uri "$Api/auth/logout" -Headers $auth | Out-Null } catch { }
    }
    New-Item -ItemType Directory -Force $SecretsDir | Out-Null
    if (Test-Path $TokenFile) { Remove-Item $TokenFile -Force }
    Set-Content -Path $TokenFile -Value $created.token -Encoding ascii -NoNewline
    & icacls $TokenFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
    Write-Ok "Registered worker '$name'; token saved in $TokenFile"
}

# Run -------------------------------------------------------------------------------------------
$env:MM_WORKER_TOKEN   = (Get-Content -Raw $TokenFile).Trim()
$env:MM_SERVER_URL     = $Server
$env:MM_MODEL_DIR      = $ModelDir
$env:MM_WORKER_THREADS = [string]$Threads
Set-Location $Repo
Write-Step "AI worker running against $Server with $Threads threads. Ctrl+C to stop."
& $WorkerPython -m backend.ai.worker
$code = $LASTEXITCODE
Remove-Item Env:MM_WORKER_TOKEN -ErrorAction SilentlyContinue
if ($code -eq 2) { Write-Warn 'Configuration error (see above). If the token was revoked, run again with -NewToken.' }
exit $code
