#!/usr/bin/env sh
# Build the Mahiki desktop app for macOS: Mahiki.app with icon and usage strings, inside a .dmg.
# Run from the repo root on a Mac:  sh packaging/build_app_macos.sh
# Output: dist/Mahiki-macos.dmg   (unsigned; see docs/INSTALL.md for opening it)
set -eu
VERSION="${MAHIKI_VERSION:-0.1.0}"
python3 -m venv .build-venv-app
. .build-venv-app/bin/activate
python -m pip install --quiet -r desktop/requirements.txt -r packaging/requirements-build.txt
rm -rf build/icons && python packaging/make_icons.py build/icons
iconutil -c icns build/icons/Mahiki.iconset -o build/icons/Mahiki.icns
MAHIKI_ICON="$(pwd)/build/icons/Mahiki.icns" MAHIKI_VERSION="$VERSION" pyinstaller --noconfirm --clean \
  --distpath dist --workpath build packaging/desktop.spec
test -d dist/Mahiki.app || { echo "dist/Mahiki.app was not made"; exit 1; }
STAGE=build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R dist/Mahiki.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"   # so the .dmg shows a drag-to-Applications target
cp packaging/README-MACOS.txt "$STAGE/"
rm -f dist/Mahiki-macos.dmg
hdiutil create -volname "Mahiki" -srcfolder "$STAGE" -ov -format UDZO dist/Mahiki-macos.dmg
echo "Built: dist/Mahiki-macos.dmg"
