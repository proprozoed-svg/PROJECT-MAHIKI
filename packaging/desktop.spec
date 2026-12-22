# PyInstaller spec for the Mahiki desktop app. Used by the app build scripts in packaging/.
# Run from the repo root through the build scripts, which set MAHIKI_ICON and MAHIKI_VERSION.
# -*- mode: python ; coding: utf-8 -*-
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821  (SPECPATH is set by PyInstaller)
ICON = os.environ.get("MAHIKI_ICON") or None
VERSION = os.environ.get("MAHIKI_VERSION", "0.1.0")

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "packaging", "desktop_entry.py")],
    pathex=[ROOT, os.path.join(ROOT, "desktop")],
    binaries=[],
    # The Hindi translation is a data file: without this line the installed app silently stays English.
    datas=[(os.path.join(ROOT, "desktop", "mahiki_desktop", "translations", "*.qm"),
            os.path.join("mahiki_desktop", "translations"))],
    # keystore.py imports keyring by name, which PyInstaller cannot see.
    hiddenimports=["keyring"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Mahiki",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # no console window on Windows and macOS
    icon=ICON,              # Windows .ico, macOS .icns; ignored on Linux
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Mahiki",
)

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="Mahiki.app",
        icon=ICON,
        bundle_identifier="org.mahiki.desktop",
        info_plist={
            "CFBundleName": "Mahiki",
            "CFBundleDisplayName": "Mahiki",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            # Shown by macOS the first time voice input asks for the microphone.
            "NSMicrophoneUsageDescription":
                "Mahiki uses the microphone only when you press the voice button, to turn your speech into text.",
            # macOS has no Info.plist key for the Accessibility permission. The system asks for it
            # the first time the app needs it (the "stop all tasks" hotkey). This key covers the
            # Apple Events automation prompt, which the app may also trigger.
            "NSAppleEventsUsageDescription":
                "Mahiki can send Apple Events on your behalf only when you ask it to. Accessibility access for the stop hotkey is requested by macOS when you turn that hotkey on.",
        },
    )
