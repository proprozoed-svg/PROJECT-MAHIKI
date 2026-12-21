"""Linux X11 backend for the desktop tools. Off unless the owner turns it on in desktop.json.

- Commands run as argument lists with no shell. Each has a timeout and an output cap.
- list_windows uses `wmctrl -l`. xdotool is only checked as a present-tool probe, nothing else.
- app.open never builds a command from a name. A name must be in the owner's map in desktop.json,
  and the command is the one the owner wrote there. Models and tasks cannot add commands.
- Needs DISPLAY to be set. Without it, or without the tools, the server keeps the refusing backend.

Not built: Windows, macOS, Wayland, input injection (typing, clicks), screenshots.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from .desktop import APP_RE, REDACTED, SENSITIVE_ROLE, DesktopBackend, DesktopUnavailable, NoBackend
from .desktop import CONTROL

MAX_ATSPI_CHILDREN = 200  # children read per accessibility node: bounds the work of one read

TIMEOUT_S = 5.0
MAX_OUTPUT = 64 * 1024  # bytes read from a command before it is stopped
MAX_WINDOWS = 200
MAX_TITLE = 200
MAX_APPS = 50
MAX_ARGS = 32
REQUIRED_TOOLS = ("wmctrl", "xdotool")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class ConfigError(ValueError):
    """desktop.json is not valid. The server refuses to start with it."""


class OutputTooLarge(DesktopUnavailable):
    pass


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        killpg = getattr(os, "killpg", None)
        if killpg is not None:
            killpg(proc.pid, signal.SIGKILL)  # the command was started as its own session leader
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _check_argv(argv: object) -> list[str]:
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS:
        raise DesktopUnavailable("bad command")
    if not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
        raise DesktopUnavailable("bad command")
    return argv


APP_ENV_KEYS = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE")


def app_environment(environ) -> dict[str, str]:
    """The only environment an opened app gets. Mahiki's own settings (keys, tokens) are never passed on."""
    return {k: environ[k] for k in APP_ENV_KEYS if k in environ}


def app_folder() -> str | None:
    home = Path.home()
    return str(home) if home.is_dir() else None


def _terminate_group(proc) -> None:
    killpg = getattr(os, "killpg", None)
    try:
        if killpg is not None:
            killpg(proc.pid, signal.SIGTERM)  # the app was started as its own session leader
        else:
            proc.terminate()
    except (OSError, ProcessLookupError):
        pass


class SubprocessRunner:
    """Runs commands with no shell, with a time limit and an output cap."""

    def run(self, argv: list[str], timeout: float = TIMEOUT_S, max_output: int = MAX_OUTPUT) -> str:
        argv = _check_argv(argv)
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, shell=False, close_fds=True, start_new_session=True)
        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            _kill_group(proc)

        timer = threading.Timer(timeout, expire)
        timer.start()
        try:
            data = proc.stdout.read(max_output + 1)
            if len(data) > max_output:
                _kill_group(proc)
                raise OutputTooLarge("command output was too large")
            code = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                _kill_group(proc)
                proc.wait()
            proc.stdout.close()
        if timed_out.is_set():
            raise DesktopUnavailable("command timed out")
        if code != 0:
            raise DesktopUnavailable(f"command failed (exit {code})")
        return data.decode("utf-8", errors="replace")

    def spawn(self, argv: list[str]):
        """Start a program and return at once, with its handle. Output is discarded. The program gets only
        APP_ENV_KEYS from the server's environment, and starts in the owner's home folder."""
        argv = _check_argv(argv)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False, close_fds=True, start_new_session=True,
                                env=app_environment(os.environ), cwd=app_folder())


def _digest_file(path: str | Path) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


class AtspiReader:
    """Reads one window's accessibility tree through pyatspi. The module is imported only on first use,
    so the server runs fine without it. Nothing here clicks, types or changes a window."""

    def __init__(self, loader: Callable[[], object] | None = None) -> None:
        self._loader = loader or (lambda: importlib.import_module("pyatspi"))
        self._module: object | None = None

    def _load(self):
        if self._module is None:
            try:
                self._module = self._loader()
            except Exception:
                raise DesktopUnavailable("AT-SPI is not installed (pyatspi); accessibility reading is off") from None
        return self._module

    @staticmethod
    def _kids(node) -> list:
        try:
            count = min(int(node.childCount), MAX_ATSPI_CHILDREN)
            return [node.getChildAtIndex(i) for i in range(count)]
        except Exception:  # a node that vanished or refuses is skipped, not fatal
            return []

    @staticmethod
    def _attr(getter) -> str:
        try:
            return str(getter())
        except Exception:
            return ""

    def read_tree(self, window: str, depth: int, max_nodes: int) -> dict:
        atspi = self._load()
        try:
            desktop = atspi.Registry.getDesktop(0)
        except Exception:
            raise DesktopUnavailable("AT-SPI registry is not reachable") from None
        frame = None
        for app in self._kids(desktop):
            for child in self._kids(app):
                if self._attr(child.getRoleName) == "frame" and self._attr(lambda c=child: c.name) == window:
                    frame = child
                    break
            if frame is not None:
                break
        if frame is None:
            raise DesktopUnavailable("no window with that name in the accessibility tree")
        nodes: list[dict] = []
        truncated = False
        stack = [(frame, 0)]  # depth-first, in the order the tree shows them
        while stack:
            node, level = stack.pop()
            if len(nodes) >= max_nodes:
                truncated = True
                break
            role = self._attr(node.getRoleName)
            # Secret fields: the name is never read, so it cannot reach the result.
            name = REDACTED if SENSITIVE_ROLE.search(role) else self._attr(lambda n=node: n.name)
            nodes.append({"depth": level, "role": role, "name": name})
            if level < depth:
                for kid in reversed(self._kids(node)):
                    stack.append((kid, level + 1))
        return {"window": window, "nodes": nodes, "truncated": truncated}


def _comm(pid: int | None) -> str:
    if pid is None:
        return ""
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


class X11Backend(DesktopBackend):
    def __init__(self, apps: dict[str, list[str]], runner=None, which: Callable[[str], str | None] = shutil.which,
                 config_path: str | Path | None = None, config_digest: str | None = None,
                 accessibility: bool = False, atspi: AtspiReader | None = None) -> None:
        self.apps = apps
        self.runner = runner or SubprocessRunner()
        self._which = which
        self.config_path = config_path
        self.config_digest = config_digest
        self.accessibility = accessibility  # off unless desktop.json says "accessibility": true
        self.atspi = atspi or AtspiReader()
        self._spawned: list = []  # apps this backend opened, so the kill switch can stop them

    def focused_window(self) -> dict:
        self._check_config()
        self._need_tools()
        wid = self.runner.run(["xdotool", "getwindowfocus"]).strip()
        if not wid.isdigit():
            raise DesktopUnavailable("no focused window")
        try:
            pid_text = self.runner.run(["xdotool", "getwindowpid", wid]).strip()
            pid = int(pid_text) if pid_text.isdigit() else None
        except DesktopUnavailable:  # some windows do not publish a pid
            pid = None
        title = self.runner.run(["xdotool", "getwindowname", wid]).rstrip("\n")
        return {"app": _comm(pid), "title": title, "pid": pid}

    def read_tree(self, window: str, depth: int, max_nodes: int) -> dict:
        self._check_config()
        if not self.accessibility:
            raise DesktopUnavailable('accessibility reading is off: set "accessibility": true in desktop.json')
        return self.atspi.read_tree(window, depth, max_nodes)

    def _check_config(self) -> None:
        """Fail closed: if desktop.json changed after start, refuse until the server restarts."""
        if self.config_path is not None and _digest_file(self.config_path) != self.config_digest:
            raise DesktopUnavailable("desktop.json changed since the server started; restart the server to apply it")

    def _need_tools(self) -> None:
        missing = [t for t in REQUIRED_TOOLS if self._which(t) is None]
        if missing:
            raise DesktopUnavailable(f"not installed: {', '.join(missing)}")

    def list_windows(self) -> list[str]:
        self._check_config()
        self._need_tools()
        out = self.runner.run(["wmctrl", "-l"])
        titles: list[str] = []
        for line in out.splitlines()[:MAX_WINDOWS]:
            parts = line.split(None, 3)  # id, desktop, host, title
            if len(parts) == 4:
                # Control characters (newlines, escapes) become spaces, so a title cannot forge a second window line.
                titles.append(CONTROL_CHARS.sub(" ", parts[3])[:MAX_TITLE].strip())
        return titles

    def open_app(self, name: str) -> None:
        self._check_config()
        self._need_tools()
        if not isinstance(name, str) or not APP_RE.fullmatch(name) or name not in self.apps:
            raise DesktopUnavailable("app is not in the owner's desktop.json map")
        proc = self.runner.spawn(self.apps[name])
        if proc is not None:
            self._spawned = [p for p in self._spawned if p.poll() is None] + [proc]

    def argv_for(self, name: str) -> list[str] | None:
        return list(self.apps[name]) if name in self.apps else None

    def stop_spawned(self) -> None:
        for proc in self._spawned:
            if proc.poll() is None:
                _terminate_group(proc)
        self._spawned = []


MAX_BLOCKLIST = 100


def extra_blocklist(path: str | Path) -> tuple[str, ...]:
    """Extra never-grant terms from desktop.json. They are added to the built-in list, never replace it."""
    terms = load_config(path).get("blocklist", [])
    return tuple(terms)


def load_config(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        return {"enabled": False}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError(f"{p.name} is not valid JSON") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{p.name} must be an object")
    unknown = set(data) - {"enabled", "dry_run", "apps", "accessibility", "blocklist"}
    if unknown:
        raise ConfigError(f"{p.name}: unknown setting {sorted(unknown)[0]}")
    if not isinstance(data.get("enabled", False), bool) or not isinstance(data.get("dry_run", True), bool):
        raise ConfigError(f"{p.name}: enabled and dry_run must be true or false")
    apps = data.get("apps", {})
    if not isinstance(apps, dict) or len(apps) > MAX_APPS:
        raise ConfigError(f"{p.name}: apps must be a map of up to {MAX_APPS} names")
    for name, argv in apps.items():
        if not APP_RE.fullmatch(name):
            raise ConfigError(f"{p.name}: bad app name {name!r}")
        if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS or not all(
                isinstance(a, str) and a and "\x00" not in a for a in argv):
            raise ConfigError(f"{p.name}: the command for {name!r} must be a list of strings")
    if not isinstance(data.get("accessibility", False), bool):
        raise ConfigError(f"{p.name}: accessibility must be true or false")
    terms = data.get("blocklist", [])
    if not isinstance(terms, list) or len(terms) > MAX_BLOCKLIST or not all(
            isinstance(t, str) and 1 <= len(t.strip()) <= 64 and not CONTROL.search(t) for t in terms):
        raise ConfigError(f"{p.name}: blocklist must be up to {MAX_BLOCKLIST} names of 1 to 64 characters")
    return data


def build_desktop(path: str | Path, runner=None, which: Callable[[str], str | None] = shutil.which,
                  environ=os.environ, platform: str = sys.platform,
                  user32=None) -> tuple[DesktopBackend, bool, str]:
    """(backend, dry_run, reason). Off unless desktop.json enables it, so the default is the refusing backend.

    On Windows this gives the read-only window listing (desktop_win). On Linux it gives the X11 backend."""
    cfg = load_config(path)
    if not cfg.get("enabled", False):
        return NoBackend(), True, "desktop control is off (desktop.json: enabled is false)"
    if platform.startswith("win"):
        from .desktop_win import WindowsBackend

        return WindowsBackend(user32), cfg.get("dry_run", True), "Windows: read-only window listing"
    if platform == "darwin":
        from .desktop_mac import MacBackend

        return MacBackend(runner=runner, which=which), cfg.get("dry_run", True), "macOS: read-only app listing"
    if not environ.get("DISPLAY"):
        return NoBackend(), True, "desktop control is off: no DISPLAY (X11 session) is set"
    apps: dict[str, list[str]] = {}
    for name, argv in cfg.get("apps", {}).items():
        resolved = list(argv)
        if not os.path.isabs(resolved[0]):
            found = which(resolved[0])
            if found is None:
                raise ConfigError(f"{Path(path).name}: {resolved[0]!r} for {name!r} is not installed")
            resolved[0] = found
        apps[name] = resolved
    dry_run = cfg.get("dry_run", True)
    missing = [t for t in REQUIRED_TOOLS if which(t) is None]
    reason = "X11 on" + (f"; not installed: {', '.join(missing)}" if missing else "")
    backend = X11Backend(apps, runner=runner, which=which, config_path=path,
                         config_digest=_digest_file(path),
                         accessibility=cfg.get("accessibility", False) is True)
    return backend, dry_run, reason
