Mahiki for macOS (unsigned build)

1. Drag Mahiki.app onto the Applications folder in this window.
2. Open it from Applications. The first time, macOS may refuse. Then:
   right-click (or Control-click) Mahiki.app, choose Open, and click Open again.
3. To keep it in the Dock: while Mahiki is open, right-click its Dock icon, choose Options, then Keep in Dock.
   Or drag Mahiki.app from Applications onto the Dock.

If macOS still refuses, open Terminal and run:
   xattr -dr com.apple.quarantine /Applications/Mahiki.app

Voice input and the stop hotkey are not in this build yet (their optional packages are not bundled).
The Mahiki server must be running for the app to talk to it (see docs/INSTALL.md).
