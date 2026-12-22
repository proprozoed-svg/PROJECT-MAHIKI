"""macOS read-only app listing and the desktop doctor. Fake runner only, except the skip-on-non-mac test."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.desktop import DesktopTools, DesktopUnavailable, FakeBackend, NoBackend
from mahiki.desktop_doctor import run_doctor
from mahiki.desktop_mac import MAX_APPS, MacBackend
from mahiki.desktop_x11 import build_desktop


class FakeRunner:
    def __init__(self, output: str = "") -> None:
        self.output = output
        self.runs: list[list[str]] = []
        self.spawns: list[list[str]] = []

    def run(self, argv, timeout=5.0, max_output=0):
        self.runs.append(list(argv))
        return self.output

    def spawn(self, argv):
        self.spawns.append(list(argv))


def has_lsappinfo(name):
    return "/usr/bin/lsappinfo" if name == "lsappinfo" else None


class ListApps(unittest.TestCase):
    def test_returns_first_quoted_name_per_line(self) -> None:
        out = '"Finder" ASN:0x0-0x1001:\n"Notes" ASN:0x0-0x2002: extra "ignored"\nno name here\n'
        runner = FakeRunner(out)
        names = MacBackend(runner=runner, which=has_lsappinfo).list_windows()
        self.assertEqual(names, ["Finder", "Notes"])
        self.assertEqual(runner.runs, [["lsappinfo", "visibleProcessList"]])  # argument list, no shell

    def test_control_characters_and_length_are_capped(self) -> None:
        long = "A" * 500
        names = MacBackend(runner=FakeRunner(f'"Bad\x1b[31m name"\n"{long}"\n'), which=has_lsappinfo).list_windows()
        self.assertEqual(names[0], "Bad [31m name")
        self.assertEqual(len(names[1]), 200)

    def test_at_most_the_cap_of_apps(self) -> None:
        out = "".join(f'"App{i}"\n' for i in range(MAX_APPS + 20))
        self.assertEqual(len(MacBackend(runner=FakeRunner(out), which=has_lsappinfo).list_windows()), MAX_APPS)

    def test_refused_without_lsappinfo(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            MacBackend(runner=FakeRunner(), which=lambda n: None).list_windows()

    def test_no_accessibility_no_input_no_opening(self) -> None:
        backend = MacBackend(runner=FakeRunner(), which=has_lsappinfo)
        for name in ("click", "type_text", "screenshot", "close_window"):
            self.assertFalse(hasattr(backend, name), name)
        with self.assertRaises(DesktopUnavailable):
            backend.open_app("Notes")

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_lists_real_apps(self) -> None:
        self.assertIsInstance(MacBackend().list_windows(), list)


class Config(unittest.TestCase):
    def test_darwin_gets_the_read_only_backend_and_off_stays_off(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "desktop.json"
            off, _, _ = build_desktop(path, platform="darwin", environ={})
            self.assertIsInstance(off, NoBackend)
            path.write_text(json.dumps({"enabled": True}), encoding="utf-8")
            on, _, reason = build_desktop(path, platform="darwin", environ={}, which=has_lsappinfo,
                                          runner=FakeRunner())
            self.assertIsInstance(on, MacBackend)
            self.assertIn("macOS", reason)


class Doctor(unittest.TestCase):
    def test_off_says_so_and_runs_nothing(self) -> None:
        lines: list[str] = []
        code = run_doctor(DesktopTools(NoBackend()), "off", enabled=False, out=lines.append)
        self.assertEqual(code, 0)
        self.assertTrue(any("Self-test: skipped" in l for l in lines))
        self.assertTrue(any(l.startswith("Permission prompts:") for l in lines))

    def test_self_test_lists_through_the_gateway_and_prints_a_dry_run_journal_line(self) -> None:
        backend = FakeBackend(["Notes", "Browser"])
        backend.apps = {"Calc": ["/usr/bin/calc"]}  # the doctor reads the mapped apps from the backend
        lines: list[str] = []
        desktop = DesktopTools(backend, dry_run=False)  # the doctor still forces dry run itself
        code = run_doctor(desktop, "on", enabled=True, out=lines.append)
        self.assertEqual(code, 0)
        self.assertTrue(any("2 item(s)" in l and "Notes" in l for l in lines))
        journal = next(l for l in lines if l.startswith("Journal line"))
        self.assertIn('"decision": "dry_run"', journal)
        self.assertIn('"tool": "app.open"', journal)
        self.assertEqual(backend.opened, [])  # nothing was opened

    def test_cli_command_runs(self) -> None:
        from mahiki.__main__ import main

        with tempfile.TemporaryDirectory() as home, mock.patch.dict("os.environ", {"MAHIKI_HOME": home}):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["desktop", "doctor"])
            self.assertEqual(code, 0)
            self.assertIn("Platform:", out.getvalue())


if __name__ == "__main__":
    unittest.main()
