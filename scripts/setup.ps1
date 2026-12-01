$ErrorActionPreference = "Stop"
if (!(Test-Path .venv\Scripts\python.exe)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
}
& .venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
& .venv\Scripts\python.exe scripts\demo.py seed
if ($LASTEXITCODE -ne 0) { throw "Search / KB / agent setup failed" }
