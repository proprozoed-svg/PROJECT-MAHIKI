# Build a single-file Mahiki executable on Windows.
# Run from the repo root in PowerShell:  .\packaging\build.ps1
# Output: dist\mahiki.exe. Build on Windows for Windows.
$ErrorActionPreference = "Stop"
python -m venv .build-venv
.\.build-venv\Scripts\python.exe -m pip install --quiet -r packaging\requirements-build.txt
.\.build-venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --name mahiki `
  --paths . `
  --distpath dist --workpath build --specpath build `
  packaging\run_mahiki.py
Write-Host "Built: dist\mahiki.exe"
