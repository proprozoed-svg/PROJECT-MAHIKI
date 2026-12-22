# Mahiki desktop app

Native desktop frontend (PySide6 / Qt) for Windows, Linux and macOS. Talks to the Mahiki backend through one interface, `mahiki_desktop/api.py`.

## Screens

- **Sign in**: type your name and the key your admin gave you when your account was made. The key is never saved.
- **Chat**: send a message; Enter sends, Shift+Enter adds a line. The Mahiki companion sits above the transcript: a static placeholder drawn with shapes (idle, listening, thinking, speaking). Hide it in Settings. No art files, no new packages.
- **Plan**: the tracked steps of the latest task.
- **Memory**: what Mahiki remembers, with Forget per fact.
- **Approvals**: tier-3 actions show their exact text. Nothing runs until you press Approve.
- **Tasks**: background tasks with a goal and a fixed list of steps. See Tasks below.
- **Models**: which local models are installed, with copy-command buttons for missing ones.
- **Voice**: push to talk, a mic level meter and a transcript. Speech goes through one interface (`mahiki_desktop/voice.py`). This build has no speech engine, so the button is off; mock mode uses a fake one for tests and screenshots.
- **Audit**: the server's audit summary in plain words (tools used, approvals, denials, outside hosts, limit refusals, whether the audit log check passed). Read only. It calls `GET /api/v1/audit/summary`, as documented in PR #16 (`docs/API.md`), and a live test checks it. The app shows "this server is too old" when the route is missing.
- **Settings**: server address, local model route (this computer, or another Ollama address), chat / code / small model names, Test connection, sign out. Test connection checks the addresses as typed, shows a plain result, and saves nothing. Chat still goes through the Mahiki server.

Shortcuts: Ctrl+1 to Ctrl+9 switch sections.

Stop all my tasks: a red button on every screen, and an item in the tray menu. It calls `POST /tasks/stop`, which stops only your own active tasks. The status line shows the server's global stop as read-only when it is on. This app never turns the global stop on or off.

## Tasks

- Create a task: a goal (1 to 200 characters), steps (one per line, `tool {json args}`, for example `fs.read {"path": "notes.txt"}`), and grants (the tools the task may use, separated by commas). Every step's tool must be granted.
- Dry run is on by default. A dry-run task logs what each step would do and calls no tool. Each dry-run task is labelled `[DRY RUN]` in the list and has a banner in its detail pane. A live task says `LIVE`.
- The detail pane shows state, the exact action waiting for approval (Approve / Deny), Cancel task, and the activity log.
- Grants cannot be changed after a task is created: the server has no route for it.
- Routes (PR #14, `claude/backend-users-tasks`, commit `204dc56f`): `GET/POST /tasks`, `GET /tasks/{id}`, `POST /tasks/{id}/cancel`, `POST /tasks/{id}/decide`, `POST /tasks/stop` (the caller's own tasks only), `GET /kill-switch` (read-only here).
- The global switch: `PUT /kill-switch` needs the admin key (`X-Admin-Key`). A signed-in user gets 403, so this app never sends the key. While it is on, new tasks get 409. It is released from the command line on the server computer: `python -m mahiki kill off`.

## First run and errors

The first sign-in opens a welcome dialog that lists what works now and what is not built yet. Closing it, by any means, marks it as seen.

- A banner at the top says what is missing and shows the exact command, with a Copy button:
  - Mahiki server not running: `python -m mahiki serve`
  - Ollama not running: `ollama serve`
  - A model not downloaded: `ollama pull <model>`
- **Models** screen: each configured model, Installed or Missing, and a Copy button for each pull command. "Check again" re-checks.
- Sign-in shows the server command in plain words when the server is not running.
- Too many wrong keys: the name is locked for 15 minutes. Sign-in says so.
- Session ended (30 minutes idle, or 12 hours after login): sign-in asks again, and the message you were sending is kept in the chat box.
- Sign out calls `POST /logout` so the server ends the session too.
- Settings holds the Ollama address (default `http://localhost:11434`).
- The app reads the server's `GET /status` (Ollama reachable, installed models, pull commands). When the server is down, it checks Ollama itself as a fallback. Mock mode uses its own fake checks.

## Approvals

- The Approvals item shows how many are waiting, for example "Approvals (2)".
- A new approval that arrives while the window is in the background sends a desktop notification with the exact action. Where the OS has a tray, the notification is a tray message; elsewhere the taskbar flashes. Notifications are not shown while the window is in front.
- Each approval alerts once. The system tray icon (where the OS has one) has a menu with Show and Quit.
- Checks run every 5 seconds. While the server is unreachable, the checks slow down, up to once a minute. Checks stop on sign-out.

Each waiting card shows a countdown. When it runs out, the card says "Denied (no answer). Nothing ran.",
its buttons turn off, and the server denies it too: a request with no answer in five minutes cannot be
approved any more (`docs/API.md`, Approvals; the window is `MAHIKI_APPROVAL_NO_ANSWER_S` on the server).
Settings shows approvals today: how many came up, how many you approved or denied, and how many ran out.
The app has no edit step, so every approval covers the exact action shown; "approved without change" is
therefore the same as "approved". The counter stays on this computer and resets each day.

## Stop hotkeys

- **Ctrl+Shift+K** stops all your own tasks from any screen of the window (no confirmation).
- **Optional, system-wide.** Settings has a checkbox to stop your tasks from any window with the same
  keys. It is off by default and needs the optional `pynput` package (`pip install pynput`). Without it
  the checkbox says so and nothing is watched. `pynput` is not in `requirements.txt`; the reason is in
  ARCHITECTURE.md. The key press reaches the app through a signal, so the stop runs on the screen thread.

## Chats

- The left panel of the Chat screen lists your chats. New chat, open one, or delete one (asks first).
- A message goes to the open chat. Opening a chat shows its saved turns.
- Routes: `GET/POST /conversations`, `GET/DELETE /conversations/{id}`, and `conversation` on `POST /chat`, as in docs/API.md.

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

End to end against the real server: check out the backend (`claude/backend-users`) and point the test at it. The test starts its own server on a free port with a temp data folder.

```
git worktree add --detach /tmp/backend origin/claude/backend-users
MAHIKI_BACKEND_DIR=/tmp/backend QT_QPA_PLATFORM=offscreen python -m unittest tests.test_e2e -v
```

Live task tests (`LiveTasksTest`) run on their own server, because the global switch is server-wide. They need the PR #14 backend at `204dc56f` or later: `git worktree add --detach /tmp/backend origin/claude/backend-users-tasks`.

`QT_QPA_PLATFORM=offscreen` lets the UI tests run without a display (CI and headless Linux). On Linux the Qt libraries (libEGL, libxkbcommon, libdbus, libfontconfig) must be installed.

Screenshots of each screen: `python tools/screenshots.py` writes PNGs to `screenshots/`.

## Packaging

One PyInstaller spec, `packaging/desktop.spec`, builds every desktop bundle. See `docs/INSTALL.md`. CI builds and starts the Linux, macOS and Windows bundles offscreen. They are not signed or notarized.

## Design notes

- Dark theme. Body and muted text are 7:1 or better on every surface (WCAG AAA), and controls have a visible 2 px accent focus ring.
- The window opens at 1100x720 and cannot be made smaller than 800x600. Every screen is checked at 800x600 with nothing cut off (`tests/test_small_screens.py`), and every control can take the keyboard. Ctrl+1 to Ctrl+9 switch screens.
- Each screen has an accessible name. Status is shown with a symbol and text, not color alone.
- Backend calls run on a worker thread, so the window does not freeze while the model works.
- Only `api.py` knows the server routes. When `docs/API.md` lands, only that file changes.

## Server passphrase

If the owner set `MAHIKI_ENTRY_PASSPHRASE` on the server, type it in **Server passphrase** on the sign-in screen. It is sent on every request and kept in the OS keyring for that server address only.

## NOT_BUILT

Things this slice does not do yet:

- **Live approvals.** The end-to-end test (`tests/test_e2e.py`) runs against the real server and passes login, memory, chat plumbing, plan, rules and the dead-session check. It cannot produce a tier-3 approval: no chat path in the backend raises one yet (specialists return files, which Core writes as tier-1 sandbox writes). So the approval screen is only checked against an empty queue and the unknown-id refusal.
- **Tray on a real desktop.** The Stop all my tasks item is checked offscreen, where no tray exists.
- **Live model.** No local model runs in the test, so chat answers come back `failed`. Real answers need Ollama or another local model running.
- **Login route.** `POST /api/v1/login` is confirmed in `docs/API.md`. The key is sent once, never saved and never logged. The token lives in memory only, and sign-out clears it. Only the name is saved on this computer.
- **Voice engine.** The Voice screen and the `SpeechBackend` interface exist. The optional faster-whisper engine (`pip install faster-whisper sounddevice`, chosen in Settings) is written but not in `requirements.txt`, and it is off by default. Not tested here with a real microphone or a downloaded model. Nothing is recorded unless the engine is installed and you hold the talk button.
- **Approval deadline on background tasks.** The five-minute deadline covers approvals on chat (the cards). A background task waiting for approval stays in `needs_approval` until someone answers or stops it.
- **System-wide hotkey on real desktops.** The pynput backend is tested with a stand-in module. It was not run on Windows, macOS or Linux desktops, and macOS may need Accessibility permission for it.
- **Companion.** A static placeholder drawn with shapes (`views/companion.py`), with four states. No animation, no avatar art. Real avatar work is not started.
- **Export and backup.** No screen for it. The server side is a separate pull request (#17).
- **Audit against an old server.** The Audit screen needs `GET /api/v1/audit/summary` (PR #16). An older server shows "this server is too old". The live audit test expects the route, so it fails against a server without it.
- **Signing.** The installers are unsigned, so Windows and macOS warn on first start. No auto-update.
- **Session expiry on a real clock.** The 30-minute idle expiry is checked with the stub, not by waiting 30 minutes on the live server.
- **Tray and notifications on real desktops.** Checked offscreen, where no tray exists. Not seen on Windows, macOS or Linux desktops.
- **Live conversation limit.** The 100-chat limit message is only checked against the stub.
- **Real model answers.** The banner and the Models screen are tested with fake probes and the stub server. Real Ollama checks were not run here, because this container has no Ollama.
- **Real-OS testing.** Tests run on Linux with Qt's offscreen platform. Windows and macOS windows were not opened.
- **Model quality.** The mock backend is scripted. Its replies prove the screens work, not the model.
- **Streaming replies.** Chat shows the full reply at once.
- **Multiple sign-ins on one machine.** One saved name per computer.
- **Light theme.** Text size can be changed in Settings; there is no light theme.
- **Hindi.** The main screens are translated as a first draft. A Hindi speaker has not checked it, and some messages stay in English.
- **Screenshots at 2x.** Screenshots use Qt's default scale, not a 2x retina render.
