#!/usr/bin/env sh
# Build the Mahiki desktop app for Linux: a folder, an icon, a desktop-entry installer, one .tar.gz.
# Run from the repo root:  sh packaging/build_app_linux.sh
# Output: dist/Mahiki-linux.tar.gz
set -eu
VERSION="${MAHIKI_VERSION:-0.1.0}"
python3 -m venv .build-venv-app
. .build-venv-app/bin/activate
python -m pip install --quiet -r desktop/requirements.txt -r packaging/requirements-build.txt
rm -rf build/icons && python packaging/make_icons.py build/icons
MAHIKI_ICON="" MAHIKI_VERSION="$VERSION" pyinstaller --noconfirm --clean \
  --distpath dist --workpath build packaging/desktop.spec
STAGE=build/Mahiki-linux
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R dist/Mahiki "$STAGE/Mahiki"
cp build/icons/mahiki.png "$STAGE/mahiki.png"
cp packaging/install_linux_desktop_entry.sh "$STAGE/"
cp packaging/README-LINUX.txt "$STAGE/"
tar -czf dist/Mahiki-linux.tar.gz -C build Mahiki-linux
echo "Built: dist/Mahiki-linux.tar.gz"
