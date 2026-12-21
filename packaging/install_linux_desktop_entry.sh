#!/usr/bin/env sh
# Add Mahiki to your application menu and dock/launcher (per user, no root needed).
# Run from the unpacked folder:  sh install_linux_desktop_entry.sh
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/Mahiki/Mahiki"
[ -x "$APP" ] || { echo "Cannot find $APP. Run this script from the unpacked Mahiki folder."; exit 1; }
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$ICON_DIR" "$APPS_DIR"
cp "$HERE/mahiki.png" "$ICON_DIR/mahiki.png"
cat > "$APPS_DIR/mahiki.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Mahiki
Comment=Your local AI companion
Exec="$APP"
Icon=mahiki
Terminal=false
Categories=Utility;
StartupWMClass=Mahiki
DESKTOP
chmod +x "$APPS_DIR/mahiki.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" || true
echo "Mahiki added to your applications menu."
echo "To pin it to the dock or taskbar: open the application menu, find Mahiki, and choose Add to Favorites / Pin (the exact menu name depends on your desktop)."
