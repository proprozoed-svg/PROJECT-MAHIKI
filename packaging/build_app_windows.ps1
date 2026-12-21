# Build the Mahiki desktop app for Windows: a folder, an icon, a Start menu script, one .zip.
# Run from the repo root in PowerShell:  .\packaging\build_app_windows.ps1
# Output: dist\Mahiki-windows.zip
$ErrorActionPreference = "Stop"
$version = if ($env:MAHIKI_VERSION) { $env:MAHIKI_VERSION } else { "0.1.0" }
python -m venv .build-venv-app
.\.build-venv-app\Scripts\python.exe -m pip install --quiet -r desktop\requirements.txt -r packaging\requirements-build.txt
if (Test-Path build\icons) { Remove-Item -Recurse -Force build\icons }
.\.build-venv-app\Scripts\python.exe packaging\make_icons.py build\icons
$env:MAHIKI_ICON = (Resolve-Path build\icons\mahiki.ico).Path
$env:MAHIKI_VERSION = $version
.\.build-venv-app\Scripts\pyinstaller.exe --noconfirm --clean --distpath dist --workpath build packaging\desktop.spec
$stage = "build\Mahiki-windows"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Path $stage | Out-Null
Copy-Item -Recurse dist\Mahiki "$stage\Mahiki"
Copy-Item packaging\Add-StartMenuShortcut.ps1 $stage\
Copy-Item packaging\README-WINDOWS.txt $stage\
if (Test-Path dist\Mahiki-windows.zip) { Remove-Item dist\Mahiki-windows.zip }
Compress-Archive -Path "$stage\*" -DestinationPath dist\Mahiki-windows.zip
Write-Host "Built: dist\Mahiki-windows.zip"
