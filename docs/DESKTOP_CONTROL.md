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
| Read-only focus and accessibility tree (X11: `xdotool`, AT-SPI through `pyatspi`) | `mahiki/desktop.py`, `mahiki/desktop_x11.py` | built, tested with fake runners and a fake pyatspi. Off unless `desktop.json` sets `"accessibility": true` (the tree only). Real checks skip without the tools. |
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
| `screen.focused_window` | 0 (read-only) | returns the foreground app, title and pid | the task's grant. Takes no arguments. |
| `screen.read_tree` | 0 (read-only) | returns the accessibility tree of one named window: role and name per node | the task's grant, and `"accessibility": true` in `desktop.json`. Arguments: `window` (required), `depth` 1 to 6 (default 3), `max_nodes` 1 to 500 (default 200). Every text field is untrusted data and is marked so in the result. |
| `app.open` | 2 (desktop action) | opens one app | the task's grant, the app in the task's `app_scope`, the app in `desktop.json`. A real open (`dry_run` off in `desktop.json`) also needs the owner's approval of the exact action. Dry run needs no approval. |

- Deny by default. A tool that is not on a task's grants is refused. A chat turn has no desktop
  tools at all.
- Grants and `app_scope` are fixed when the task is created. Nothing widens them later.
- Every `app.open` writes journal lines to the owner's journal: `dry_run` for a dry run; for a real open,
  `started` first, then `opened` or `failed`. A `started` with no end line means the outcome is unknown: check it.
- A real `app.open` stops at `needs_approval` and shows the exact action, including the command from
  `desktop.json` (`app.open {"name": "Calc", "argv": ["/usr/bin/calc"]}`). If that command changes, the
  approval no longer matches and you are asked again. Nothing opens until you approve it. One approval covers one open, and an approval is spent before the app is asked to open, so a later journal error never opens it twice. An approval with no answer is denied after `MAHIKI_APPROVAL_NO_ANSWER_S` seconds (default 300; 10 s to 24 h), and a late approve is refused. Deny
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

## Never-grant list

Some windows and apps are never reachable, whatever the grant says: password managers and keychains, banking
and payment apps, system settings, terminals and shells, admin consoles and system monitors. The list is in
`mahiki/desktop.py` (`NEVER_GRANT`). A name matches when the term appears as a whole word in the app name, the
process name or the title, case ignored.

- `screen.list_windows` leaves blocked titles out and reports how many (`hidden`).
- `screen.focused_window`, `screen.read_tree` and `app.open` refuse blocked names.
- `focus_matches` is never true on a blocked window.
- `desktop.json` can add terms with `"blocklist": ["Acme Vault"]` (up to 100 names of 1 to 64 characters). It
  cannot remove built-in terms.

Names are folded before the check: compatibility forms (full-width, ligatures), zero-width and bidi characters
removed, case ignored, and common look-alike letters mapped to Latin. A term matches at the start of a word, so
`1Password7` and `xterm2` are caught. The owning application is checked before an accessibility tree is read,
and the program an app name runs is checked as well as the name.

The list is by name. A window called something else is not caught, so it is a guard, not a sandbox.

## Programs and approvals

The `desktop.json` apps run by absolute path. Tools (`wmctrl`, `xdotool`) are resolved once at start, and a
folder that another user can write, or that is in the server user's home or a temp folder, is refused. The
program's digest is part of each approval, so a swapped program needs a new approval, and each open checks the
digest again.

## Accessibility tree and secret fields

`screen.read_tree` redacts secret fields by role (password, secure, secret, credential). Their names are never
read from AT-SPI and come back as `[redacted]`. Turn the tree on with `"accessibility": true` in `desktop.json`.

## Focus check for future clicks and typing

No click or typing tool exists yet. When one is built, it must call `focus_matches(target)` before and after its action,
where `target` holds the `app`, `title` or `pid` it expects. It returns True only when the foreground window matches
every field given, and it returns False on any failure. The action must stop when it is False. The check is a
snapshot: focus can still change between the check and the action.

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
between the claim and the action blocks it too.

Apps the server opened are stopped (SIGTERM to their process group) while the kill switch is on. The
server checks this on every pass, so it can take a few hundred milliseconds. An app that starts a
background process of its own may keep that process running.

An app's whole process tree is marked with a token in its environment. The kill switch stops every process with
that token (SIGTERM, then SIGKILL after two seconds). This works on Linux. A cgroup or Job Object scope is not
built.

Opened apps get a short allow-list of environment variables only (`PATH`, `HOME`, `DISPLAY` and a few
session keys). Mahiki's keys and tokens are never passed on. They start in the owner's home folder.

The kill switch can be turned on over the API with the admin key. It can be turned off only from the
server's own command line (`python -m mahiki kill off`); the API answers 403.

## Not built

- App opening on Windows and macOS (listing is built, read-only). Wayland backend (design in docs/BACKENDS.md).
- macOS Screen Recording (window titles), Accessibility and Automation permissions. Not requested by the code.
- A signed macOS helper app, so the permission prompts show a clear name.
- Input injection: typing, mouse clicks, keyboard shortcuts.
- Screenshots, and reading typed text or window contents beyond the accessibility tree.
- Clicks, typing and key presses. `focus_matches` is in place for them.
- Closing, moving or focusing windows.
- Per-app arguments chosen by a task. The command in `desktop.json` is the only one that runs.
- A real-display test run in CI. The smoke test runs only where `wmctrl`, `xdotool` and `DISPLAY` exist.
