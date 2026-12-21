Mahiki for Windows (unsigned build)

1. Unzip the whole folder somewhere permanent, such as Documents\Mahiki. Do not run it from inside the zip.
2. Open PowerShell in that folder and run:
     powershell -ExecutionPolicy Bypass -File .\Add-StartMenuShortcut.ps1
   Add -Desktop for a desktop shortcut too.
3. Start Mahiki from the Start menu, or double-click Mahiki\Mahiki.exe.

Windows may say "Windows protected your PC" because the app is not signed yet.
Click "More info", then "Run anyway". See docs/INSTALL.md.

The Mahiki server must be running for the app to talk to it (see docs/INSTALL.md).
