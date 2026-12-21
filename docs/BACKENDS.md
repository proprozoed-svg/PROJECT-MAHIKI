# Desktop backends: design

Status of each platform, what it can and cannot do, and what the user will be asked. Read with
docs/DESKTOP_CONTROL.md, which covers the tools, tiers and config.

Every backend sits behind `DesktopBackend` (mahiki/desktop.py). The tools, grants, scope, dry run,
approval and journal are the same on every platform. A backend only answers two questions:
"what windows are there" and "open this named app".

Common rules for every backend:

- Off unless the owner sets `enabled: true` in desktop.json. Bad config stops the server from starting.
- Read-only first. Listing windows changes nothing. Opening an app is tier 2 and needs approval for
  each real open.
- No input injection (typing, clicks, shortcuts) and no screenshots in any backend yet.
- Commands are argument lists, never shell strings, and app names only reach the owner's map.

## Windows

**Status:** read-only window listing is built (`mahiki/desktop_win.py`). Opening apps is refused until
it is designed. Tests use a fake user32; one real test runs only on Windows.

**How it works**

- `list_windows`: `EnumWindows` with a callback, `IsWindowVisible`, `GetWindowTextLengthW` and
  `GetWindowTextW`, through ctypes. Titles are cleaned and capped. Nothing is changed.
- `open_app` (planned): `ShellExecuteW` with the `open` verb, and only for the command the owner maps
  to the app name in desktop.json. No command line is built from a task.

**Can do:** list visible top-level window titles; open an owner-mapped program.

**Cannot do (yet):** see windows of other users' sessions; read a window's contents; type or click;
close, move or focus windows; open a program that is not in the owner's map.

**Permission prompts**

- Listing titles: normally none. Some protected or elevated windows report no title to a normal process.
- Opening a program: Windows may show a SmartScreen warning for an unknown or unsigned program, and
  UAC if the program asks for administrator rights. The server does not elevate, so a UAC prompt
  means the program itself wants more rights. Treat that as a refusal.
- No input or screen-capture prompt, because none of that is built.

## macOS

**Status:** read-only app listing built via `lsappinfo visibleProcessList` (argument list, no shell,
timeout, 200-app cap, control characters removed). Window titles are not read. Opening apps is refused.
The `lsappinfo` output format and the prompts are to be verified on a real Mac.

Design notes below; the Quartz window-title path is still not built.

**How it would work**

- Listing windows: `CGWindowListCopyWindowInfo` (Quartz). Owner names come without permission, but
  window titles need Screen Recording permission.
- Opening an app: `NSWorkspace openApplicationAtURL` (or `open -a` with an argument list) for the
  owner-mapped app only.
- Anything that controls other apps' windows or reads their UI would go through Accessibility
  (`AXUIElement`). That is not planned: it is the most powerful permission and the riskiest.

**Can do (once built):** list owner names of windows; open an owner-mapped app.

**Cannot do:** read window titles without Screen Recording; control or read other apps without
Accessibility; act on system dialogs; act without the user's own login session.

**Permission prompts (TCC)**

- Screen Recording: the first time titles are requested, macOS asks the user to allow the server's
  terminal or app. The server must say that it is asking for titles, and must work without them if
  the user says no.
- Accessibility: asked the first time anything needs it. Not requested by this design.
- Automation (Apple Events) for scripting another app: a prompt per target app. Not used by this design.
- Prompts are tied to the app that runs the server. A signed helper app would be needed to show a
  clear name in those prompts. That is a packaging task for later.

## Wayland (Linux)

**Status:** design only. The X11 backend does not work on a pure Wayland session, because `wmctrl`
and `xdotool` talk to X11. XWayland windows are visible to X11 tools, but native Wayland windows are not.

**How it would work**

- Window listing: no general Wayland protocol lets an ordinary client list other apps' windows. The
  portal route is the only supported one, and it needs the user's consent. Without consent the answer
  is "not available", not an empty list that looks like "no windows".
- Opening an app: `org.freedesktop.portal.OpenURI` or a desktop entry launched through the portal,
  for the owner-mapped app only.
- Input injection through `org.freedesktop.portal.RemoteDesktop` and screenshots through
  `org.freedesktop.portal.ScreenCast`. Both are not planned. Each session needs a user prompt.

**Can do (once built):** open an owner-mapped app through the portal; list windows only where the
compositor or portal allows it.

**Cannot do:** list native windows without consent; inject input silently; capture the screen silently;
use X11 tools on a native Wayland session.

**Permission prompts**

- Each portal request shows a system dialog: the user picks what to share or allows the request. The
  server cannot skip it and must not try to.
- Some compositors show a persistent "screen is being shared" indicator while a session is open.
  The server must end a session as soon as the task ends or the kill switch is on.

## Decision points before building macOS app opening, titles, or Wayland

1. Whether a helper app with a stable name is worth it for the macOS prompts.
2. Whether Wayland window listing matters, given that the portal may refuse it on most setups.
3. Whether any backend should ever get Accessibility or RemoteDesktop access. The current answer is no.
