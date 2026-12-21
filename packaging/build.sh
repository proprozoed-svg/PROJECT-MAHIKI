#!/usr/bin/env sh
# Build a single-file Mahiki executable on Linux or macOS.
# Run from the repo root:  sh packaging/build.sh
# Output: dist/mahiki (Linux) or dist/mahiki (macOS). Build on the OS you ship for.
set -eu
python3 -m venv .build-venv
. .build-venv/bin/activate
python -m pip install --quiet -r packaging/requirements-build.txt
pyinstaller --noconfirm --clean --onefile --name mahiki \
  --paths . \
  --distpath dist --workpath build --specpath build \
  packaging/run_mahiki.py
echo "Built: dist/mahiki"
