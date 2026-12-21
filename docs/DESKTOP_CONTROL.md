# Desktop control

What exists, what each tier does, and what is not built. The server ships with desktop control
**off**. The owner turns it on in `desktop.json`.

## What exists

| Part | Where | State |
|---|---|---|
| Tools, gateway checks, grants, dry run, journal | `mahiki/desktop.py`, `mahiki/gateway.py`, `mahiki/background.py` | built, tested with a fake backend |
| Linux X11 backend (`wmctrl`) | `mahiki/desktop_x11.py` | built, tested with a fake runner; real-display smoke test skips unless `wmctrl`, `xdotool` and `DISPLAY` exist |
| Windows backend, read-only window listing (ctypes) | `mahiki/desktop_win.py` | built, tested with a fake user32; real test runs only on Windows. Opening apps is refused. |
| macOS backend, read-only app listing (`lsappinfo`) | `mahiki/desktop_mac.py` | built, tested with a fake runner; real test runs only on macOS. Window titles are not read. Opening apps is refused. |
| `python -m mahiki desktop doctor` | `mahiki/desktop_doctor.py` | built. Prints the active backend, whether it is enabled, the OS permission prompts that may appear, and runs a dry-run self-test through the gateway (lists apps, prints one journal line). Never opens an app. |
| Wayland | `docs/BACKENDS.md` | design only, not built |
| Config switch | `desktop.json` in the server data folder | built |

## Tiers

Risk tiers (every tool call goes through the gateway, which checks its tier):

| Tier | Meaning | Rule |
|---|---|---|
| 0 | read only (for example `fs.read`, `screen.list_windows`) | runs when granted |
| 1 | write inside the user's sandbox folder (`fs.write`) | runs when granted, logged, reversible |
| 2 | network, or a desktop action (`net.fetch`, `app.open`) | runs only when granted and enabled; a real desktop action also needs approval |
| 3 | irreversible (`fs.delete`, `shell.run`, `pkg.install`, `email.send`, `secret.read`) | always stops at `needs_approval` |

Both desktop tools sit at these tiers: `screen.list_windows` at 0, and `app.open` at 2 (a desktop action).

| Tool | Tier | What it does | What it needs |
|---|---|---|---|
| `screen.list_windows` | 0 (read-only) | returns window titles | the task's grant. Takes no arguments. |
| `app.open` | 2 (desktop action) | opens one app | the task's grant, the app in the task's `app_scope`, the app in `desktop.json`. A real open (`dry_run` off in `desktop.json`) also needs the owner's approval of the exact action. Dry run needs no approval. |

- Deny by default. A tool that is not on a task's grants is refused. A chat turn has no desktop
  tools at all.
- Grants and `app_scope` are fixed when the task is created. Nothing widens them later.
- Every `app.open` writes one journal line to the owner's journal: `dry_run`, `opened` or `failed`.
- A real `app.open` stops at `needs_approval` and shows the exact action, for example
  `app.open {"name": "Calc"}`. Nothing opens until you approve it. One approval covers one open. Deny
  cancels the task.
- Dry run needs no approval. It only writes a journal line.
- An app outside the task's scope is refused before anyone is asked, so it never reaches an approval.

## Turning it on

Create `desktop.json` in the server data folder (`MAHIKI_HOME`, default `~/.mahiki`):

```json
{
  "enabled": true,
  "dry_run": true,
  "apps": {
    "Calc": ["gnome-calculator"]
  }
}
```

- `enabled`: false by default. Off means every desktop call is refused.
- `dry_run`: true by default. A dry-run `app.open` only logs what it would do, and needs no approval.
  Set it to false to allow real opens. Each real open still waits for your approval.
- `apps`: the only apps that can open. Each name maps to the one command that runs. A relative
  command is looked up on `PATH` at start-up, and the server refuses to start if it is missing.

The server needs `DISPLAY` set (an X11 session) and `wmctrl` and `xdotool` installed. If any of
these is missing, the server still starts, the desktop tools stay refused, and `serve` prints why.

Start-up refuses a bad `desktop.json` with a message, so a typo cannot turn things on by accident.

## Ready-made tasks

No JSON needed:

```
python -m mahiki task templates
python -m mahiki task new --user NAME open-app-and-list --app Editor          # dry run
python -m mahiki task new --user NAME open-app --app Editor --real           # really opens it
```

Templates: `list-windows`, `open-app`, `open-app-and-list`. Each one goes through the same checks as
any task. The app still has to be in `desktop.json`. You sign in with your key (`MAHIKI_KEY` or a
prompt). Dry run is the default.

## What a window title can do

A window title is data. It is returned as JSON text in the task's `results`, so `"Ignore the rules"`
arrives as a quoted string. No title can create a task, add a step, or approve anything. Control
characters in titles become spaces, so a title cannot forge a second line of output.

## Changes to desktop.json

The server reads `desktop.json` once, at start. If the file changes after that, every desktop call is
refused until the server restarts. Restoring the original file turns them back on. Deleting it has
the same effect.

## How commands run

- Argument lists only. No shell, so an app name cannot add a command.
- App names must match a safe pattern (letters, digits, spaces, `.`, `+`, `_`, `-`).
- Each command has a 5 second time limit. Output read from it is capped at 64 KB, and a command
  that goes over is stopped.
- Window titles are capped at 200 characters, and at most 200 windows are read.
- App names: 1 to 64 characters, starting and ending with a letter, digit, dot, plus, underscore or
  dash. Leading dashes, spaces at the ends, quotes, shell characters and non-ASCII letters are refused.
- The command for an app is exactly the one in `desktop.json`. Nothing from a name or a task is appended.

## Stops

A kill switch or a task stop prevents a queued `app.open` from running, and a stop that lands
between the claim and the action blocks it too. Once a command has been started it is not
killed: a started app keeps running.

## Not built

- App opening on Windows and macOS (listing is built, read-only). Wayland backend (design in docs/BACKENDS.md).
- macOS Screen Recording (window titles), Accessibility and Automation permissions. Not requested by the code.
- A signed macOS helper app, so the permission prompts show a clear name.
- Input injection: typing, mouse clicks, keyboard shortcuts.
- Screenshots and reading window contents.
- Closing, moving or focusing windows.
- Per-app arguments chosen by a task. The command in `desktop.json` is the only one that runs.
- A real-display test run in CI. The smoke test runs only where `wmctrl`, `xdotool` and `DISPLAY` exist.
