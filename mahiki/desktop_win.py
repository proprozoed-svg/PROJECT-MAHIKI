"""Windows backend for the desktop tools: read-only window listing only, through ctypes.

- list_windows calls EnumWindows and GetWindowTextW on each visible window. Nothing is changed.
- app.open is not built for Windows yet. It is refused, so a Windows server never opens an app.
- No input injection (typing, clicks), no window control, no screenshots.
- Off unless desktop.json enables it, the same rules as X11.

The Win32 calls go through a small user32 object. The real one is built only on Windows. Tests pass a
fake one, so the logic runs on any system.
"""
from __future__ import annotations

import re
import sys
from typing import Any, Callable

from .desktop import DesktopBackend, DesktopUnavailable

MAX_WINDOWS = 200
MAX_TITLE = 200
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def real_user32() -> Any:
    """The real user32 wrapper. Only works on Windows; everywhere else it refuses."""
    if not sys.platform.startswith("win"):
        raise DesktopUnavailable("Windows window listing needs Windows")
    import ctypes
    from ctypes import wintypes

    lib = ctypes.windll.user32
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class _User32:
        def make_enum_proc(self, fn: Callable[[int, int], bool]) -> Any:
            return proc_type(fn)

        def EnumWindows(self, proc: Any, lparam: int) -> bool:
            return bool(lib.EnumWindows(proc, lparam))

        def IsWindowVisible(self, hwnd: int) -> bool:
            return bool(lib.IsWindowVisible(hwnd))

        def GetWindowTextLengthW(self, hwnd: int) -> int:
            return int(lib.GetWindowTextLengthW(hwnd))

        def GetWindowTextW(self, hwnd: int, buf: Any, size: int) -> int:
            return int(lib.GetWindowTextW(hwnd, buf, size))

        def create_buffer(self, size: int) -> Any:
            return ctypes.create_unicode_buffer(size)

    return _User32()


class WindowsBackend(DesktopBackend):
    def __init__(self, user32: Any = None) -> None:
        self._user32 = user32  # None means: the real one, built on first use (Windows only)

    def _api(self) -> Any:
        if self._user32 is None:
            self._user32 = real_user32()
        return self._user32

    def list_windows(self) -> list[str]:
        api = self._api()
        titles: list[str] = []

        def on_window(hwnd: int, lparam: int) -> bool:
            if len(titles) >= MAX_WINDOWS:
                return False  # stop enumerating once the cap is reached
            if not api.IsWindowVisible(hwnd):
                return True
            length = api.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = api.create_buffer(length + 1)
            api.GetWindowTextW(hwnd, buf, length + 1)
            title = CONTROL_CHARS.sub(" ", str(buf.value))[:MAX_TITLE].strip()
            if title:
                titles.append(title)
            return True

        proc = api.make_enum_proc(on_window)
        api.EnumWindows(proc, 0)
        return titles

    def open_app(self, name: str) -> None:
        raise DesktopUnavailable("opening apps is not built for Windows yet")
