"""Desktop tools behind the gateway: list windows (read-only) and open an app (tier 2).

- Only the gateway runs these. A tool needs its name on the task's grants and, for app.open, the app
  name in the task's app scope. Both are fixed when the task is created.
- app.open is dry-run by default: it writes a journal line saying what it would do, and calls no backend.
- Every app.open writes one line to the user's journal: dry_run, opened or failed.
- The OS side is behind DesktopBackend. This module ships NoBackend (refuses everything) and FakeBackend
  (tests). A Linux X11 backend (xdotool, wmctrl) can be added later without changing the tools.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from .gateway import Denied

# 1 to 64 characters. Starts and ends with a letter, digit, dot, plus, underscore or dash. No spaces at the ends.
APP_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 .+_-]{0,62}[A-Za-z0-9.+_-])?")


class DesktopUnavailable(RuntimeError):
    """No backend is set up on this server."""


class DesktopBackend:
    """The interface a real OS backend implements. Each method may raise DesktopUnavailable."""

    def list_windows(self) -> list[str]:
        raise NotImplementedError

    def open_app(self, name: str) -> None:
        raise NotImplementedError


class NoBackend(DesktopBackend):
    """The default: nothing on this server can touch the desktop."""

    def list_windows(self) -> list[str]:
        raise DesktopUnavailable("no desktop backend on this server")

    def open_app(self, name: str) -> None:
        raise DesktopUnavailable("no desktop backend on this server")


class FakeBackend(DesktopBackend):
    """For tests. Records what was asked; never touches the OS."""

    def __init__(self, windows: list[str] | None = None) -> None:
        self.windows = list(windows or [])
        self.opened: list[str] = []

    def list_windows(self) -> list[str]:
        return list(self.windows)

    def open_app(self, name: str) -> None:
        self.opened.append(name)


class DesktopTools:
    def __init__(self, backend: DesktopBackend | None = None, dry_run: bool = True) -> None:
        self.backend = backend or NoBackend()
        self.dry_run = dry_run  # app.open only logs until this is set to False

    def handlers(self, user_id: str, journal, scope: frozenset[str]) -> dict[str, Callable[[dict[str, Any]], Any]]:
        """Handlers for one step. `journal` is the user's own journal; `scope` is the task's app scope."""

        def list_windows(args: dict[str, Any]) -> dict[str, Any]:
            if args:
                raise Denied("screen.list_windows takes no arguments")
            try:
                return {"windows": self.backend.list_windows()}
            except DesktopUnavailable as exc:
                raise Denied(str(exc)) from None

        def app_open(args: dict[str, Any]) -> str:
            name = args.get("name")
            if not isinstance(name, str) or not APP_RE.fullmatch(name):
                raise Denied("bad app name")
            if name not in scope:
                raise Denied("app is not in this task's scope")
            if self.dry_run:
                journal.append(user_id, "desktop_open", tool="app.open", item=name, decision="dry_run")
                return f"dry run: would open {name}"
            try:
                self.backend.open_app(name)
            except Exception as exc:  # refused, not retried: a failed open is a policy-level failure here
                journal.append(user_id, "desktop_open", tool="app.open", item=name, decision="failed")
                raise Denied(str(exc) or "could not open the app") from None
            journal.append(user_id, "desktop_open", tool="app.open", item=name, decision="opened")
            return f"opened {name}"

        return {"screen.list_windows": list_windows, "app.open": app_open}
