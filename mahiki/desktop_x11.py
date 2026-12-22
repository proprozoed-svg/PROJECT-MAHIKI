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
import tempfile
import threading
from pathlib import Path
from typing import Callable

from .desktop import APP_RE, REDACTED, SENSITIVE_ROLE, DesktopBackend, DesktopUnavailable, NoBackend, SpawnRecord
from . import winjob
from .desktop import CONTROL

MAX_ATSPI_CHILDREN = 200  # children read per accessibility node: bounds the work of one read

TIMEOUT_S = 5.0
MAX_OUTPUT = 64 * 1024  # bytes read from a command before it is stopped
MAX_WINDOWS = 200
MAX_TITLE = 200
MAX_APPS = 50
MAX_ARGS = 32
REQUIRED_TOOLS = ("wmctrl", "xdotool")
from .desktop import CONTROL as CONTROL_CHARS  # same set everywhere: C0, C1, format and line separators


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


KILL_GRACE_S = 2.0  # an app that ignores SIGTERM is killed after this long


def marked_pids(token: str) -> list[int]:
    """Processes that carry this app's token in their environment, Linux only. A child that leaves its
    process group, double-forks, or is reparented still has the variable, so it is found here."""
    found: list[int] = []
    if not token or not os.path.isdir("/proc"):
        return found
    needle = b"MAHIKI_APP_TOKEN=" + token.encode("ascii")
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            data = Path("/proc", entry, "environ").read_bytes()
        except OSError:
            continue
        if needle in data.split(b"\0"):
            found.append(int(entry))
    return found


def _signal_pid(pid: int, sig) -> None:
    try:
        os.kill(pid, sig)
    except (OSError, ProcessLookupError):
        pass


def _signal_group(proc, sig) -> None:
    killpg = getattr(os, "killpg", None)
    try:
        if killpg is not None:
            killpg(proc.pid, sig)  # the app was started as its own session leader
        elif sig == getattr(signal, "SIGTERM", None):
            proc.terminate()
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        pass


def _terminate_tree(proc) -> None:
    """Ask the whole tree to stop: the app's group, then every process that carries its token. Whatever is
    still running after KILL_GRACE_S is killed with SIGKILL."""
    token = getattr(proc, "mahiki_token", None)
    token = token if isinstance(token, str) else ""
    job = getattr(proc, "mahiki_job", None)
    if winjob.available() and job is not None:  # Windows: the job object ends the whole tree at once (see winjob.py, not run here)
        winjob.terminate_job(job)
        return
    term = signal.SIGTERM
    kill = getattr(signal, "SIGKILL", signal.SIGTERM)
    if proc.poll() is None:
        _signal_group(proc, term)
    for pid in marked_pids(token):
        _signal_pid(pid, term)

    def later() -> None:
        if proc.poll() is None:
            _signal_group(proc, kill)
        for pid in marked_pids(token):
            _signal_pid(pid, kill)

    timer = threading.Timer(KILL_GRACE_S, later)
    timer.daemon = True
    timer.start()


class SubprocessRunner:
    """Runs commands with no shell, with a time limit and an output cap."""

    def run(self, argv: list[str], timeout: float = TIMEOUT_S, max_output: int = MAX_OUTPUT) -> str:
        argv = _check_argv(argv)
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, shell=False, close_fds=True, start_new_session=True,
                                env=app_environment(os.environ))  # no keys or MAHIKI_* secrets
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
        token = os.urandom(16).hex()  # marks this app's whole process tree, see marked_pids
        env = {**app_environment(os.environ), "MAHIKI_APP_TOKEN": token}
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False, close_fds=True, start_new_session=True,
                                env=env, cwd=app_folder())
        proc.mahiki_token = token
        proc.mahiki_job = winjob.create_job(proc.pid) if winjob.available() else None
        return proc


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

    def read_tree(self, window: str, depth: int, max_nodes: int, check=None) -> dict:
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
        if check is not None and not check(self._attr(lambda: app.name)):
            raise DesktopUnavailable("that application is on the never-grant list")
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
                 accessibility: bool = False, atspi: AtspiReader | None = None,
                 tool_paths: dict[str, str] | None = None, app_digests: dict[str, str] | None = None) -> None:
        self.apps = apps
        self.runner = runner or SubprocessRunner()
        self._which = which
        self.config_path = config_path
        self.config_digest = config_digest
        self.pinned = tool_paths is not None  # built by build_desktop: tools come only from tool_paths
        self.tool_paths = dict(tool_paths or {})  # resolved at start; see build_desktop
        self.app_digests = dict(app_digests or {})  # sha256 of each mapped program, taken at start
        self.accessibility = accessibility  # off unless desktop.json says "accessibility": true
        self.atspi = atspi or AtspiReader()
        self._spawned: list = []  # apps this backend opened, so the kill switch can stop them

    def focused_window(self) -> dict:
        self._check_config()
        self._need_tools()
        wid = self.runner.run([self._tool("xdotool"), "getwindowfocus"]).strip()
        if not wid.isdigit():
            raise DesktopUnavailable("no focused window")
        try:
            pid_text = self.runner.run([self._tool("xdotool"), "getwindowpid", wid]).strip()
            pid = int(pid_text) if pid_text.isdigit() else None
        except DesktopUnavailable:  # some windows do not publish a pid
            pid = None
        title = self.runner.run([self._tool("xdotool"), "getwindowname", wid]).rstrip("\n")
        return {"app": _comm(pid), "title": title, "pid": pid}

    def read_tree(self, window: str, depth: int, max_nodes: int, check=None) -> dict:
        self._check_config()
        if not self.accessibility:
            raise DesktopUnavailable('accessibility reading is off: set "accessibility": true in desktop.json')
        return self.atspi.read_tree(window, depth, max_nodes, check=check)

    def _check_config(self) -> None:
        """Fail closed: if desktop.json changed after start, refuse until the server restarts."""
        if self.config_path is not None and _digest_file(self.config_path) != self.config_digest:
            raise DesktopUnavailable("desktop.json changed since the server started; restart the server to apply it")

    def _need_tools(self) -> None:
        if self.pinned:  # resolved at start: only those count, a PATH lookup now does not
            missing = [t for t in REQUIRED_TOOLS if t not in self.tool_paths]
        else:
            missing = [t for t in REQUIRED_TOOLS if self._which(t) is None]
        if missing:
            raise DesktopUnavailable(f"not installed or not in a safe folder: {', '.join(missing)}")

    def _tool(self, name: str) -> str:
        """The absolute path resolved at start, so a later PATH change cannot swap the program."""
        if self.pinned:
            if name not in self.tool_paths:
                raise DesktopUnavailable(f"{name} is not available from a safe folder")
            return self.tool_paths[name]
        return name

    def program_digest(self, name: str) -> str | None:
        """Digest of the program an app name runs now. Shown in the approval, so a swap needs a new one."""
        if name not in self.apps:
            return None
        return _digest_file(self.apps[name][0])

    def list_windows(self) -> list[str]:
        self._check_config()
        self._need_tools()
        out = self.runner.run([self._tool("wmctrl"), "-l"])
        titles: list[str] = []
        for line in out.split("\n")[:MAX_WINDOWS]:  # only real newlines end a window line
            parts = line.split(None, 3)  # id, desktop, host, title
            if len(parts) == 4:
                # Control characters (newlines, escapes) become spaces, so a title cannot forge a second window line.
                titles.append(CONTROL_CHARS.sub(" ", parts[3])[:MAX_TITLE].strip())
        return titles

    def open_app(self, name: str):
        self._check_config()
        self._need_tools()
        if not isinstance(name, str) or not APP_RE.fullmatch(name) or name not in self.apps:
            raise DesktopUnavailable("app is not in the owner's desktop.json map")
        argv = self.apps[name]
        if name in self.app_digests and _digest_file(argv[0]) != self.app_digests[name]:
            raise DesktopUnavailable(f"the program for {name} changed since the server started; restart to apply it")
        proc = self.runner.spawn(argv)
        if proc is None:
            return None
        self._spawned = [p for p in self._spawned if p.poll() is None] + [proc]
        return SpawnRecord(proc.pid, getattr(proc, "mahiki_token", ""))

    def stop_record(self, record) -> None:
        _terminate_tree(record)  # works from a record alone: the group and the token

    def argv_for(self, name: str) -> list[str] | None:
        return list(self.apps[name]) if name in self.apps else None

    def stop_spawned(self) -> None:
        for proc in self._spawned:
            if proc.poll() is None:
                _terminate_tree(proc)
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


def _unsafe_folder(path: str) -> bool:
    """True when the file's folder can be written by other users (group or world write bit), or lies in the
    server user's home or a temp folder, where a program can be planted."""
    folder = os.path.dirname(os.path.abspath(path))
    home = os.path.expanduser("~")
    tmp = tempfile.gettempdir()
    for risky in (home, tmp):
        if risky and (folder == risky or folder.startswith(risky.rstrip(os.sep) + os.sep)):
            return True
    try:
        mode = os.stat(folder).st_mode
    except OSError:
        return True
    return bool(mode & 0o022)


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
    digests: dict[str, str] = {}
    for name, argv in cfg.get("apps", {}).items():
        resolved = list(argv)
        if not os.path.isabs(resolved[0]):
            found = which(resolved[0])
            if found is None:
                raise ConfigError(f"{Path(path).name}: {resolved[0]!r} for {name!r} is not installed")
            resolved[0] = os.path.abspath(found)
        if _unsafe_folder(resolved[0]):
            raise ConfigError(f"{Path(path).name}: the program for {name!r} is in a folder other users can write")
        apps[name] = resolved
        digest = _digest_file(resolved[0])
        if digest is not None:  # a program that is not there yet is checked when it is first used
            digests[name] = digest
    dry_run = cfg.get("dry_run", True)
    tool_paths: dict[str, str] = {}
    for tool in REQUIRED_TOOLS:
        found = which(tool)
        if found is not None and not _unsafe_folder(os.path.abspath(found)):
            tool_paths[tool] = os.path.abspath(found)
    missing = [t for t in REQUIRED_TOOLS if t not in tool_paths]
    reason = "X11 on" + (f"; not installed or not in a safe folder: {', '.join(missing)}" if missing else "")
    backend = X11Backend(apps, runner=runner, which=which, config_path=path,
                         config_digest=_digest_file(path),
                         accessibility=cfg.get("accessibility", False) is True,
                         tool_paths=tool_paths, app_digests=digests)
    return backend, dry_run, reason
