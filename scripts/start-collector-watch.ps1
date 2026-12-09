# Starts the single Collector Pro synchronization worker (watch), resuming from the durable checkpoint.
# The reader key is taken from COLLECTOR_READER_API_KEY if already set, otherwise asked without echo.
# It is passed only to the worker's environment: never printed, never written to disk.
param(
    [string]$Root = "",  # vide = BOURSAMIND_COLLECTOR_ROOT (.env) ou storage/corpus
    [string]$Collector = "http://127.0.0.1:18481",
    [int]$Interval = 60,
    [int]$BatchSize = 5
)
$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project ".venv\Scripts\python.exe"
Set-Location $project
if (-not $Root) { $Root = & $python -c "from app.config import COLLECTOR_ROOT; print(COLLECTOR_ROOT)" }

$running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match "app\.ingestion\.collector_sync\s+watch" }
if ($running) {
    throw "Un watch est deja actif (PID $($running.ProcessId -join ', ')). Aucun second worker n'est lance."
}
try {
    Invoke-RestMethod -Uri "$Collector/health" -TimeoutSec 10 | Out-Null
} catch {
    throw "Collector injoignable sur $Collector (tunnel SSH ferme ?)."
}

$key = $env:COLLECTOR_READER_API_KEY
if (-not $key) {
    $secure = Read-Host "Cle READER Collector (saisie masquee)" -AsSecureString
    $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
try {
    Invoke-WebRequest -UseBasicParsing -Uri "$Collector/api/documents?limit=1" `
        -Headers @{ "X-API-Key" = $key } -TimeoutSec 15 | Out-Null
} catch {
    $key = $null
    throw "Cle refusee par Collector."
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$env:COLLECTOR_READER_API_KEY = $key
$env:COLLECTOR_SYNC_AUTOMATIC = "1"
try {
    $process = Start-Process -FilePath $python -WindowStyle Hidden -PassThru `
        -ArgumentList @("-m", "app.ingestion.collector_sync", "watch", "--interval", $Interval,
                        "--batch-size", $BatchSize, "--collector", $Collector, "--root", $Root,
                        "--config", "config\collector_sync.json") `
        -RedirectStandardOutput (Join-Path $Root "watch.$stamp.stdout.log") `
        -RedirectStandardError (Join-Path $Root "watch.$stamp.stderr.log")
} finally {
    Remove-Item Env:COLLECTOR_READER_API_KEY, Env:COLLECTOR_SYNC_AUTOMATIC -ErrorAction SilentlyContinue
    $key = $null
}
"Watch demarre : PID $($process.Id). Journaux : $Root\watch.$stamp.*.log"
