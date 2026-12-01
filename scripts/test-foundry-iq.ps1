$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = if ($env:PYTHON) {
    $env:PYTHON
} elseif (Test-Path (Join-Path $root ".venv\Scripts\python.exe")) {
    Join-Path $root ".venv\Scripts\python.exe"
} elseif (Test-Path (Join-Path $root ".venv/bin/python")) {
    Join-Path $root ".venv/bin/python"
} elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
    "python3"
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    "python"
} else {
    throw "Python is required. Create a virtual environment and install requirements.txt first."
}

Push-Location $root
try {
    & $python (Join-Path $PSScriptRoot "test-foundry-iq.py") @args
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
