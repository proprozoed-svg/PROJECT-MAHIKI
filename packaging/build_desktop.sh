#!/usr/bin/env sh
# Build the Mahiki desktop app (PySide6) as a folder on Linux or macOS.
# Run from the repo root:  sh packaging/build_desktop.sh
# Output: dist/Mahiki/ (run dist/Mahiki/Mahiki). Build on the OS you ship for.
set -eu
python3 -m venv .build-venv-desktop
. .build-venv-desktop/bin/activate
python -m pip install --quiet -r desktop/requirements.txt -r packaging/requirements-build.txt
pyinstaller --noconfirm --clean --onedir --name Mahiki \
  --paths . --paths desktop \
  --distpath dist --workpath build --specpath build \
  packaging/desktop_entry.py
echo "Built: dist/Mahiki/"
