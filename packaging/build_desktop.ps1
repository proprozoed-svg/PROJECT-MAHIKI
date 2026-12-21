# Build the Mahiki desktop app (PySide6) as a folder on Windows.
# Run from the repo root in PowerShell:  .\packaging\build_desktop.ps1
# Output: dist\Mahiki\Mahiki.exe. Build on Windows for Windows.
$ErrorActionPreference = "Stop"
python -m venv .build-venv-desktop
.\.build-venv-desktop\Scripts\python.exe -m pip install --quiet -r desktop\requirements.txt -r packaging\requirements-build.txt
.\.build-venv-desktop\Scripts\pyinstaller.exe --noconfirm --clean --onedir --name Mahiki --windowed `
  --paths . --paths desktop `
  --distpath dist --workpath build --specpath build `
  packaging\desktop_entry.py
Write-Host "Built: dist\Mahiki\Mahiki.exe"
