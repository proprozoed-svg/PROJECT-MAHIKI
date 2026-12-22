"""macOS backend for the desktop tools: read-only listing of visible app names, through lsappinfo.

- list_windows runs `lsappinfo visibleProcessList` (an argument list, no shell) and returns app names.
  It lists apps, not window titles. Window titles would need Screen Recording permission, and that is
  not asked for here.
- No Accessibility, no Automation (Apple Events), no Quartz, no pyobjc.
- app.open is not built for macOS yet. It is refused.
- No input injection and no screenshots.

Output format of lsappinfo is checked on a Mac only. The parser takes the first quoted name on each
line and ignores everything else, so an unexpected format yields fewer names, not extra actions.
"""
from __future__ import annotations

import re
import shutil
from typing import Callable

from .desktop import DesktopBackend, DesktopUnavailable

MAX_APPS = 200
MAX_NAME = 200
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
FIRST_QUOTED = re.compile(r'"([^"]+)"')


class MacBackend(DesktopBackend):
    def __init__(self, runner=None, which: Callable[[str], str | None] = shutil.which) -> None:
        if runner is None:
            from .desktop_x11 import SubprocessRunner

            runner = SubprocessRunner()
        self.runner = runner
        self._which = which

    def list_windows(self) -> list[str]:
        if self._which("lsappinfo") is None:
            raise DesktopUnavailable("lsappinfo is not available on this Mac")
        out = self.runner.run(["lsappinfo", "visibleProcessList"])
        names: list[str] = []
        for line in out.splitlines():
            match = FIRST_QUOTED.search(line)
            if match:
                names.append(CONTROL_CHARS.sub(" ", match.group(1))[:MAX_NAME].strip())
            if len(names) >= MAX_APPS:
                break
        return [n for n in names if n]

    def open_app(self, name: str) -> None:
        raise DesktopUnavailable("opening apps is not built for macOS yet")
