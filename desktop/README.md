# Mahiki desktop app

Native desktop frontend (PySide6 / Qt) for Windows, Linux and macOS. Talks to the Mahiki backend through one interface, `mahiki_desktop/api.py`.

## Screens

- **Sign in**: type your name and the key your admin gave you when your account was made. The key is never saved.
- **Chat**: send a message; Enter sends, Shift+Enter adds a line.
- **Plan**: the tracked steps of the latest task.
- **Memory**: what Mahiki remembers, with Forget per fact.
- **Approvals**: tier-3 actions show their exact text. Nothing runs until you press Approve.
- **Settings**: server address, chat / code / small model names, sign out.

Shortcuts: Ctrl+1 to Ctrl+5 switch sections.

## Run

```
pip install -r requirements.txt
python -m mahiki_desktop --mock          # scripted backend, no server needed
python -m mahiki_desktop                 # talks to the server in Settings
```

`--settings-file path.ini` stores settings in a file of your choice.

## Test

From `desktop/`:

```
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .
```

`QT_QPA_PLATFORM=offscreen` lets the UI tests run without a display (CI and headless Linux). On Linux the Qt libraries (libEGL, libxkbcommon, libdbus, libfontconfig) must be installed.

Screenshots of each screen: `python tools/screenshots.py` writes PNGs to `screenshots/`.

## Packaging (planned, not yet run)

- Windows: `pyinstaller --windowed -n Mahiki -m mahiki_desktop` (produces a folder with `Mahiki.exe`).
- macOS: same PyInstaller spec, then sign and notarize with an Apple developer ID. Needs a Mac.
- Linux: AppImage or a `.deb`. Built on a Linux runner with the same PyInstaller spec.

The PyInstaller spec file is not written yet. See NOT_BUILT.

## Design notes

- Dark theme, body text contrast above 4.5:1, font 14 px and up.
- Each screen has an accessible name. Status is shown with a symbol and text, not color alone.
- Backend calls run on a worker thread, so the window does not freeze while the model works.
- Only `api.py` knows the server routes. When `docs/API.md` lands, only that file changes.

## NOT_BUILT

Things this slice does not do yet:

- **Real backend route check.** `HttpApi` uses the routes that `mahiki/web.py` serves today. The backend API doc (`docs/API.md`) is not in the repo yet, so routes and fields may change. Tests run against a stub server, not the real one.
- **Login route.** `HttpApi.login` posts name and key to `/api/login`, a placeholder until `docs/API.md` (on the backend branch `claude/backend-users`) confirms the route and token format. The key is sent once, never saved and never logged. The token lives in memory only, and sign-out clears it. Only the name is saved on this computer.
- **Packaging.** No PyInstaller spec, no installer, no signing or notarizing. Not run on any OS.
- **Real-OS testing.** Tests run on Linux with Qt's offscreen platform. Windows and macOS windows were not opened.
- **Model quality.** The mock backend is scripted. Its replies prove the screens work, not the model.
- **Streaming replies.** Chat shows the full reply at once.
- **Multiple sign-ins on one machine.** One saved name per computer.
- **Light theme and font scaling settings.**
- **Screenshots at 2x.** Screenshots use Qt's default scale, not a 2x retina render.
