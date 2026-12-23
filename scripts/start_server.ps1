$ErrorActionPreference = "Stop"
try {
    # The script lives in scripts/, but the venv and the backend package are
    # at the repo root (PYTHONPATH=$PSScriptRoot could never import backend).
    $repoRoot = Split-Path $PSScriptRoot -Parent
    $env:PYTHONPATH = $repoRoot
    $venvPython = Join-Path $repoRoot ".venv\Scripts\uvicorn.exe"
    if (-not (Test-Path $venvPython)) {
        throw "Virtual environment not found at .venv\Scripts\uvicorn.exe. Run build.bat first."
    }
    Push-Location $repoRoot
    try {
        & $venvPython backend.main:app --reload --host 127.0.0.1 --port 8000 --log-level warning
    } finally {
        Pop-Location
    }
} catch {
    Write-Error "Failed to start server: $_"
    exit 1
}