"""Linux X11 backend. Most tests use a fake runner; none touch a real desktop.

The subprocess tests run this Python interpreter (not desktop tools) to prove the output cap and the
time limit. The smoke test runs wmctrl for real, and is skipped unless it and an X display exist.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mahiki.desktop import DesktopUnavailable, NoBackend
from mahiki.desktop_x11 import ConfigError, SubprocessRunner, X11Backend, build_desktop, load_config


class FakeRunner:
    def __init__(self, output: str = "", fail: bool = False) -> None:
        self.output = output
        self.fail = fail
        self.runs: list[list[str]] = []
        self.spawns: list[list[str]] = []

    def run(self, argv, timeout=5.0, max_output=0):
        self.runs.append(list(argv))
        if self.fail:
            raise DesktopUnavailable("command failed (exit 1)")
        return self.output

    def spawn(self, argv):
        self.spawns.append(list(argv))


ALL_TOOLS = {"wmctrl": "/usr/bin/wmctrl", "xdotool": "/usr/bin/xdotool"}


def which_all(name):
    return ALL_TOOLS.get(name)


def which_none(name):
    return None


class ListWindows(unittest.TestCase):
    def test_parses_titles_with_spaces(self) -> None:
        out = ("0x01e00003  0 myhost Notes - draft\n"
               "0x02200007 -1 myhost Desktop\n"
               "garbage\n")
        runner = FakeRunner(out)
        titles = X11Backend({}, runner=runner, which=which_all).list_windows()
        self.assertEqual(titles, ["Notes - draft", "Desktop"])
        self.assertEqual(runner.runs, [["wmctrl", "-l"]])  # an argument list, no shell

    def test_refused_when_a_tool_is_missing(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            X11Backend({}, runner=FakeRunner(), which=which_none).list_windows()

    def test_failed_command_is_a_refusal(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            X11Backend({}, runner=FakeRunner(fail=True), which=which_all).list_windows()


class OpenApp(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = FakeRunner()
        self.backend = X11Backend({"Calc": ["/usr/bin/gnome-calculator", "--standalone"]},
                                  runner=self.runner, which=which_all)

    def test_mapped_app_runs_exactly_the_configured_command(self) -> None:
        self.backend.open_app("Calc")
        self.assertEqual(self.runner.spawns, [["/usr/bin/gnome-calculator", "--standalone"]])

    def test_unmapped_name_is_refused_and_nothing_runs(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            self.backend.open_app("Terminal")
        self.assertEqual(self.runner.spawns, [])

    def test_shell_like_names_are_refused_before_any_lookup(self) -> None:
        for bad in ["Calc; rm -rf /", "Calc && id", "$(id)", "../Calc", "Calc\n"]:
            with self.assertRaises(DesktopUnavailable):
                self.backend.open_app(bad)
        self.assertEqual(self.runner.spawns, [])


class SubprocessRunnerLimits(unittest.TestCase):
    """These run Python itself, not desktop tools."""

    def test_output_cap_stops_a_chatty_command(self) -> None:
        runner = SubprocessRunner()
        argv = [sys.executable, "-c", "print('x' * 200000)"]
        with self.assertRaises(DesktopUnavailable):
            runner.run(argv, timeout=10, max_output=1024)

    def test_time_limit_stops_a_slow_command(self) -> None:
        runner = SubprocessRunner()
        started = time.monotonic()
        with self.assertRaises(DesktopUnavailable):
            runner.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5, max_output=1024)
        self.assertLess(time.monotonic() - started, 5)

    def test_rejects_non_list_commands(self) -> None:
        with self.assertRaises(DesktopUnavailable):
            SubprocessRunner().run("wmctrl -l; rm -rf /")  # a string would mean a shell: refused
        with self.assertRaises(DesktopUnavailable):
            SubprocessRunner().run(["wmctrl", "a\x00b"])


class ConfigAndSwitch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "desktop.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, data) -> None:
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_off_by_default_when_there_is_no_file(self) -> None:
        backend, dry, reason = build_desktop(self.path, platform="linux", which=which_all, environ={"DISPLAY": ":0"})
        self.assertIsInstance(backend, NoBackend)
        self.assertTrue(dry)
        self.assertIn("off", reason)

    def test_off_when_enabled_is_false(self) -> None:
        self.write({"enabled": False, "apps": {"Calc": ["/usr/bin/gnome-calculator"]}})
        backend, _, _ = build_desktop(self.path, platform="linux", which=which_all, environ={"DISPLAY": ":0"})
        self.assertIsInstance(backend, NoBackend)

    def test_off_without_a_display_even_when_enabled(self) -> None:
        self.write({"enabled": True, "apps": {}})
        backend, _, reason = build_desktop(self.path, platform="linux", which=which_all, environ={})
        self.assertIsInstance(backend, NoBackend)
        self.assertIn("DISPLAY", reason)

    def test_enabled_builds_x11_with_dry_run_on_by_default(self) -> None:
        self.write({"enabled": True, "apps": {"Calc": ["/usr/bin/gnome-calculator"]}})
        backend, dry, _ = build_desktop(self.path, platform="linux", which=which_all, environ={"DISPLAY": ":0"})
        self.assertIsInstance(backend, X11Backend)
        self.assertTrue(dry)

    def test_relative_command_is_resolved_on_the_path_at_startup(self) -> None:
        self.write({"enabled": True, "apps": {"Calc": ["gnome-calculator"]}})
        backend, _, _ = build_desktop(self.path, platform="linux", which=lambda n: "/usr/bin/" + n, environ={"DISPLAY": ":0"})
        self.assertEqual(backend.apps["Calc"], ["/usr/bin/gnome-calculator"])

    def test_missing_program_refuses_to_start(self) -> None:
        self.write({"enabled": True, "apps": {"Calc": ["no-such-program"]}})
        with self.assertRaises(ConfigError):
            build_desktop(self.path, platform="linux", which=which_none, environ={"DISPLAY": ":0"})

    def test_bad_config_refuses_to_start(self) -> None:
        for bad in [
            {"enabled": "yes"},
            {"apps": {"Calc; rm": ["/bin/true"]}},
            {"apps": {"Calc": "/bin/true; rm -rf /"}},
            {"unknown": 1},
        ]:
            self.write(bad)
            with self.assertRaises(ConfigError):
                load_config(self.path)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(self.path)


@unittest.skipUnless(shutil.which("wmctrl") and shutil.which("xdotool") and os.environ.get("DISPLAY"),
                     "needs wmctrl, xdotool and an X display")
class RealSmoke(unittest.TestCase):
    def test_list_windows_against_the_real_display(self) -> None:
        titles = X11Backend({}, runner=SubprocessRunner()).list_windows()
        self.assertIsInstance(titles, list)


if __name__ == "__main__":
    unittest.main()
