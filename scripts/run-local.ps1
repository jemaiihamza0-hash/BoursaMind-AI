$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

$env:FINANCIAL_DB_PATH = Join-Path $root "storage\databases\financial.db"
$env:RAG_DOCUMENT_DIR = Join-Path $root "storage\documents"
$env:PYTHONIOENCODING = "utf-8"

[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding

foreach ($path in @($python, $env:FINANCIAL_DB_PATH, $env:RAG_DOCUMENT_DIR)) {
    if (-not (Test-Path $path)) {
        throw "Chemin introuvable : $path"
    }
}

Push-Location $root
try {
    & $python -B -m app.rag.rag_integration --local @args
    if ($LASTEXITCODE -ne 0) {
        throw "Analyse echouee : code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
