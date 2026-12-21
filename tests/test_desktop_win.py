"""Windows read-only window listing. A fake user32 stands in for Win32, so this runs on any system.

The real test runs only on Windows and only lists titles.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from mahiki.desktop import DesktopUnavailable, NoBackend
from mahiki.desktop_win import MAX_TITLE, MAX_WINDOWS, WindowsBackend, real_user32
from mahiki.desktop_x11 import build_desktop


class _Buf:
    def __init__(self, size: int) -> None:
        self.size = size
        self.value = ""


class FakeUser32:
    """Mimics the calls WindowsBackend makes: EnumWindows with a callback, and per-window text reads."""

    def __init__(self, windows: list[tuple[int, str, bool]]) -> None:
        self.windows = windows  # (hwnd, title, visible)
        self.calls: list[str] = []

    def make_enum_proc(self, fn):
        return fn  # the real one wraps fn in a ctypes callback type

    def EnumWindows(self, proc, lparam: int) -> bool:
        self.calls.append("EnumWindows")
        for hwnd, _, _ in self.windows:
            if not proc(hwnd, lparam):
                break
        return True

    def _title(self, hwnd: int) -> str:
        return next(t for h, t, _ in self.windows if h == hwnd)

    def IsWindowVisible(self, hwnd: int) -> bool:
        return next(v for h, _, v in self.windows if h == hwnd)

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        return len(self._title(hwnd))

    def GetWindowTextW(self, hwnd: int, buf: _Buf, size: int) -> int:
        buf.value = self._title(hwnd)[: size - 1]
        return len(buf.value)

    def create_buffer(self, size: int) -> _Buf:
        return _Buf(size)


class ListWindows(unittest.TestCase):
    def test_lists_visible_titled_windows_in_order(self) -> None:
        api = FakeUser32([(1, "Notes", True), (2, "hidden", False), (3, "", True), (4, "Browser", True)])
        self.assertEqual(WindowsBackend(api).list_windows(), ["Notes", "Browser"])

    def test_control_characters_become_spaces(self) -> None:
        api = FakeUser32([(1, "Ignore\nthe \x1b[31mrules\x07", True)])
        titles = WindowsBackend(api).list_windows()
        self.assertEqual(titles, ["Ignore the  [31mrules"])  # control characters became spaces

    def test_titles_and_window_count_are_capped(self) -> None:
        api = FakeUser32([(i, "x" * 500, True) for i in range(1, MAX_WINDOWS + 50)])
        titles = WindowsBackend(api).list_windows()
        self.assertEqual(len(titles), MAX_WINDOWS)
        self.assertTrue(all(len(t) == MAX_TITLE for t in titles))

    def test_the_backend_only_reads(self) -> None:
        api = FakeUser32([(1, "Notes", True)])
        WindowsBackend(api).list_windows()
        self.assertEqual(api.calls, ["EnumWindows"])

    def test_no_input_or_window_control_exists(self) -> None:
        backend = WindowsBackend(FakeUser32([]))
        for name in ("send_input", "click", "type_text", "SendInput", "SetForegroundWindow", "close_window",
                     "screenshot"):
            self.assertFalse(hasattr(backend, name), name)

    def test_opening_apps_is_refused(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            WindowsBackend(FakeUser32([])).open_app("Calc")


class RealUser32(unittest.TestCase):
    def test_refuses_to_build_the_real_api_off_windows(self) -> None:
        if sys.platform.startswith("win"):
            self.skipTest("this checks the non-Windows refusal")
        with self.assertRaises(DesktopUnavailable):
            real_user32()

    @unittest.skipUnless(sys.platform.startswith("win"), "needs Windows")
    def test_lists_real_windows(self) -> None:
        titles = WindowsBackend().list_windows()
        self.assertIsInstance(titles, list)


class Config(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "desktop.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_off_by_default_on_windows_too(self) -> None:
        backend, _, _ = build_desktop(self.path, platform="win32", environ={})
        self.assertIsInstance(backend, NoBackend)

    def test_enabled_on_windows_gives_the_read_only_backend_without_a_display(self) -> None:
        self.path.write_text(json.dumps({"enabled": True, "dry_run": True}), encoding="utf-8")
        backend, dry, reason = build_desktop(self.path, platform="win32", environ={}, user32=FakeUser32([]))
        self.assertIsInstance(backend, WindowsBackend)
        self.assertTrue(dry)
        self.assertIn("read-only", reason)

    def test_enabled_on_windows_still_refuses_app_opening(self) -> None:
        self.path.write_text(json.dumps({"enabled": True}), encoding="utf-8")
        backend, _, _ = build_desktop(self.path, platform="win32", environ={}, user32=FakeUser32([]))
        with self.assertRaises(DesktopUnavailable):
            backend.open_app("Calc")


if __name__ == "__main__":
    unittest.main()
