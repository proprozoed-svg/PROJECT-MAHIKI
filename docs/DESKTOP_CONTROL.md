# Desktop control

What exists, what each tier does, and what is not built. The server ships with desktop control
**off**. The owner turns it on in `desktop.json`.

## What exists

| Part | Where | State |
|---|---|---|
| Tools, gateway checks, grants, dry run, journal | `mahiki/desktop.py`, `mahiki/gateway.py`, `mahiki/background.py` | built, tested with a fake backend |
| Linux X11 backend (`wmctrl`) | `mahiki/desktop_x11.py` | built, tested with a fake runner; real-display smoke test skips unless `wmctrl`, `xdotool` and `DISPLAY` exist |
| Config switch | `desktop.json` in the server data folder | built |

## Tiers

| Tool | Tier | What it does | What it needs |
|---|---|---|---|
| `screen.list_windows` | 0 (read-only) | returns window titles | the task's grant. Takes no arguments. |
| `app.open` | 2 (network-level, used here for "touches the desktop") | opens one app | the task's grant, the app in the task's `app_scope`, the app in `desktop.json`, and `dry_run` off in `desktop.json` |

- Deny by default. A tool that is not on a task's grants is refused. A chat turn has no desktop
  tools at all.
- Grants and `app_scope` are fixed when the task is created. Nothing widens them later.
- Every `app.open` writes one journal line to the owner's journal: `dry_run`, `opened` or `failed`.
- Tier 2 normally means "network", and it has no approval step here. `app.open` is allowed to run
  without approval only because every condition above holds. If you change any of them, review again.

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
- `dry_run`: true by default. A dry-run `app.open` only logs what it would do. Set it to false to
  really open apps.
- `apps`: the only apps that can open. Each name maps to the one command that runs. A relative
  command is looked up on `PATH` at start-up, and the server refuses to start if it is missing.

The server needs `DISPLAY` set (an X11 session) and `wmctrl` and `xdotool` installed. If any of
these is missing, the server still starts, the desktop tools stay refused, and `serve` prints why.

Start-up refuses a bad `desktop.json` with a message, so a typo cannot turn things on by accident.

## How commands run

- Argument lists only. No shell, so an app name cannot add a command.
- App names must match a safe pattern (letters, digits, spaces, `.`, `+`, `_`, `-`).
- Each command has a 5 second time limit. Output read from it is capped at 64 KB, and a command
  that goes over is stopped.
- Window titles are capped at 200 characters, and at most 200 windows are read.

## Stops

A kill switch or a task stop prevents a queued `app.open` from running, and a stop that lands
between the claim and the action blocks it too. Once a command has been started it is not
killed: a started app keeps running.

## Not built

- Windows, macOS and Wayland backends.
- Input injection: typing, mouse clicks, keyboard shortcuts.
- Screenshots and reading window contents.
- Closing, moving or focusing windows.
- Per-app arguments chosen by a task. The command in `desktop.json` is the only one that runs.
- A real-display test run in CI. The smoke test runs only where `wmctrl`, `xdotool` and `DISPLAY` exist.
