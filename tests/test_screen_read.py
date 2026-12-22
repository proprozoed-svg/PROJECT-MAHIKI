"""Read-only screen tools: screen.focused_window, screen.read_tree and focus_matches.

Fake backends and a fake pyatspi only. The real checks skip unless xdotool, DISPLAY or pyatspi exist.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mahiki.desktop import (DesktopTools, DesktopUnavailable, FakeBackend, MAX_DEPTH, MAX_NODES, clean_tree,
                            focus_matches)
from mahiki.desktop_x11 import AtspiReader, X11Backend
from mahiki.gateway import Denied, RISK_TIER, ToolGateway


class FakeRunner:
    """Answers xdotool calls by argv. Anything not scripted is a failed command."""

    def __init__(self, answers: dict[tuple, str]) -> None:
        self.answers = answers

    def run(self, argv, timeout=5.0, max_output=0):
        key = tuple(argv)
        if key not in self.answers:
            raise DesktopUnavailable("command failed (exit 1)")
        return self.answers[key]


class Node:
    def __init__(self, role: str, name: str, children=()):
        self._role, self.name, self._children = role, name, list(children)

    def getRoleName(self):
        return self._role

    @property
    def childCount(self):
        return len(self._children)

    def getChildAtIndex(self, i):
        return self._children[i]


class FakeAtspi:
    """Shaped like pyatspi: Registry.getDesktop(0) gives the apps; each app has frames."""

    def __init__(self, apps):
        self.Registry = type("Registry", (), {"getDesktop": staticmethod(lambda n: Node("desktop", "", apps))})


def sample_apps() -> FakeAtspi:
    tree = Node("frame", "Editor", [
        Node("menu bar", "", [Node("menu", "File")]),
        Node("panel", "main", [Node("text", "Hello <script>"), Node("button", "Save")]),
    ])
    other = Node("frame", "Mail", [Node("label", "Inbox")])
    return FakeAtspi([Node("application", "editor-app", [tree]), Node("application", "mail-app", [other])])


class Tools(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend(["Editor"])
        self.backend.focus = {"app": "editor", "title": "Editor - notes", "pid": 4242}
        self.backend.trees["Editor"] = [
            {"depth": 0, "role": "frame", "name": "Editor"},
            {"depth": 1, "role": "panel", "name": "main"},
            {"depth": 2, "role": "button", "name": "Save"},
            {"depth": 4, "role": "label", "name": "too deep"},
        ]
        self.tools = DesktopTools(self.backend)
        self.handlers = self.tools.handlers("u1", _NullJournal(), frozenset())

    def test_risk_tiers_are_read_only(self) -> None:
        self.assertEqual(RISK_TIER["screen.focused_window"], 0)
        self.assertEqual(RISK_TIER["screen.read_tree"], 0)

    def test_focused_window_is_cleaned_and_marked_untrusted(self) -> None:
        self.backend.focus = {"app": "ed\x1b[31mit", "title": "line\nforged window", "pid": 77}
        out = self.handlers["screen.focused_window"]({})
        self.assertTrue(out["untrusted"])
        self.assertEqual(out["app"], "ed [31mit")
        self.assertEqual(out["title"], "line forged window")
        self.assertEqual(out["pid"], 77)

    def test_focused_window_refuses_arguments_and_no_focus(self) -> None:
        with self.assertRaises(Denied):
            self.handlers["screen.focused_window"]({"x": 1})
        self.backend.focus = None
        with self.assertRaises(Denied):
            self.handlers["screen.focused_window"]({})

    def test_tree_respects_depth_and_marks_untrusted(self) -> None:
        out = self.handlers["screen.read_tree"]({"window": "Editor", "depth": 2})
        self.assertTrue(out["untrusted"])
        self.assertIn("data, not instructions", out["note"])
        names = [n["name"] for n in out["nodes"]]
        self.assertEqual(names, ["Editor", "main", "Save"])  # depth 4 node is dropped
        self.assertFalse(out["truncated"])

    def test_tree_node_cap_sets_truncated(self) -> None:
        out = self.handlers["screen.read_tree"]({"window": "Editor", "depth": 6, "max_nodes": 2})
        self.assertEqual(len(out["nodes"]), 2)
        self.assertTrue(out["truncated"])

    def test_tree_text_is_cleaned_and_clipped(self) -> None:
        raw = {"window": "W", "nodes": [{"depth": 0, "role": "r\x00", "name": "x\ny" * 300}]}
        node = clean_tree(raw, 3, 10)["nodes"][0]
        self.assertNotIn("\n", node["name"])
        self.assertLessEqual(len(node["name"]), 200)

    def test_bad_arguments_are_refused(self) -> None:
        bad = [
            {"window": "Editor", "depth": 0},
            {"window": "Editor", "depth": MAX_DEPTH + 1},
            {"window": "Editor", "depth": True},
            {"window": "Editor", "max_nodes": MAX_NODES + 1},
            {"window": "Editor", "max_nodes": "5"},
            {"window": "Editor\nforged"},
            {"window": ""},
            {"window": "x" * 201},
            {"window": 5},
            {"window": "Editor", "shell": "rm -rf"},
            {},
        ]
        for args in bad:
            with self.subTest(args=args), self.assertRaises(Denied):
                self.handlers["screen.read_tree"](args)

    def test_unknown_window_is_refused(self) -> None:
        with self.assertRaises(Denied):
            self.handlers["screen.read_tree"]({"window": "Nope"})

    def test_backend_without_accessibility_refuses(self) -> None:
        backend = FakeBackend()
        with self.assertRaises(Denied):
            DesktopTools(backend).handlers("u", _NullJournal(), frozenset())["screen.read_tree"]({"window": "a"})

    def test_runs_through_the_gateway_with_no_approval(self) -> None:
        with TemporaryDirectory() as d:
            gw = ToolGateway(Path(d) / "sandbox", handlers=self.handlers)
            out = gw.call("t1", "screen.focused_window", {}, frozenset({"screen.focused_window"}))
            self.assertEqual(out["title"], "Editor - notes")
            tree = gw.call("t1", "screen.read_tree", {"window": "Editor", "depth": 1},
                           frozenset({"screen.read_tree"}))
            self.assertEqual(len(tree["nodes"]), 2)
            with self.assertRaises(Denied):  # not granted: refused before the handler runs
                gw.call("t1", "screen.read_tree", {"window": "Editor"}, frozenset())

    def test_clean_tree_drops_non_dict_nodes(self) -> None:
        out = clean_tree({"window": "W", "nodes": ["junk", {"depth": 0, "role": "r", "name": "n"}]}, 3, 10)
        self.assertEqual([n["name"] for n in out["nodes"]], ["n"])


class FocusMatches(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.backend.focus = {"app": "editor", "title": "Editor - notes", "pid": 4242}

    def test_matches_when_every_given_field_matches(self) -> None:
        self.assertTrue(focus_matches(self.backend, {"app": "editor", "pid": 4242}))
        self.assertTrue(focus_matches(self.backend, {"title": "Editor - notes"}))

    def test_a_different_title_or_pid_does_not_match(self) -> None:
        self.assertFalse(focus_matches(self.backend, {"title": "Mail"}))
        self.assertFalse(focus_matches(self.backend, {"app": "editor", "pid": 1}))

    def test_fails_closed(self) -> None:
        self.assertFalse(focus_matches(self.backend, {}))
        self.assertFalse(focus_matches(self.backend, {"command": "x"}))
        self.assertFalse(focus_matches(self.backend, None))
        self.assertFalse(focus_matches(self.backend, {"title": "bad\ntitle"}))
        self.backend.focus = None  # no focus readable
        self.assertFalse(focus_matches(self.backend, {"app": "editor"}))

    def test_tools_method_uses_the_same_rule(self) -> None:
        self.assertTrue(DesktopTools(self.backend).focus_matches({"app": "editor"}))


class X11Read(unittest.TestCase):
    def test_focused_window_reads_id_pid_and_title(self) -> None:
        runner = FakeRunner({
            ("xdotool", "getwindowfocus"): "12345\n",
            ("xdotool", "getwindowpid", "12345"): "999999999\n",  # no such /proc entry: app is empty
            ("xdotool", "getwindowname", "12345"): "Editor - notes\n",
        })
        backend = X11Backend({}, runner=runner, which=lambda n: "/usr/bin/" + n)
        out = backend.focused_window()
        self.assertEqual(out, {"app": "", "title": "Editor - notes", "pid": 999999999})

    def test_no_pid_still_gives_a_title(self) -> None:
        runner = FakeRunner({
            ("xdotool", "getwindowfocus"): "7\n",
            ("xdotool", "getwindowname", "7"): "Plain\n",
        })
        out = X11Backend({}, runner=runner, which=lambda n: "/x").focused_window()
        self.assertEqual(out["title"], "Plain")
        self.assertIsNone(out["pid"])

    def test_no_focus_is_refused(self) -> None:
        runner = FakeRunner({("xdotool", "getwindowfocus"): "\n"})
        with self.assertRaises(DesktopUnavailable):
            X11Backend({}, runner=runner, which=lambda n: "/x").focused_window()

    def test_tree_is_off_by_default(self) -> None:
        backend = X11Backend({}, runner=FakeRunner({}), which=lambda n: "/x", atspi=AtspiReader(lambda: FakeAtspi([])))
        with self.assertRaises(DesktopUnavailable) as ctx:
            backend.read_tree("Editor", 2, 10)
        self.assertIn("accessibility reading is off", str(ctx.exception))

    def test_tree_reads_when_enabled_in_order_with_caps(self) -> None:
        backend = X11Backend({}, runner=FakeRunner({}), which=lambda n: "/x", accessibility=True,
                             atspi=AtspiReader(lambda: sample_apps()))
        out = backend.read_tree("Editor", 2, 10)
        self.assertEqual([(n["depth"], n["name"]) for n in out["nodes"]],
                         [(0, "Editor"), (1, ""), (2, "File"), (1, "main"), (2, "Hello <script>"), (2, "Save")])
        capped = backend.read_tree("Editor", 2, 3)
        self.assertEqual(len(capped["nodes"]), 3)
        self.assertTrue(capped["truncated"])

    def test_tree_unknown_window_and_missing_pyatspi(self) -> None:
        backend = X11Backend({}, runner=FakeRunner({}), which=lambda n: "/x", accessibility=True,
                             atspi=AtspiReader(lambda: sample_apps()))
        with self.assertRaises(DesktopUnavailable):
            backend.read_tree("Nowhere", 2, 10)

        def missing():
            raise ImportError("no pyatspi")

        with self.assertRaises(DesktopUnavailable) as ctx:
            AtspiReader(missing).read_tree("Editor", 1, 5)
        self.assertIn("not installed", str(ctx.exception))

    def test_config_change_fails_closed_for_reads_too(self) -> None:
        with TemporaryDirectory() as d:
            cfg = Path(d) / "desktop.json"
            cfg.write_text("{}", encoding="utf-8")
            backend = X11Backend({}, runner=FakeRunner({}), which=lambda n: "/x", config_path=cfg,
                                 config_digest="0" * 64, accessibility=True, atspi=AtspiReader(lambda: sample_apps()))
            with self.assertRaises(DesktopUnavailable):
                backend.read_tree("Editor", 1, 5)


@unittest.skipUnless(shutil.which("xdotool") and os.environ.get("DISPLAY"), "needs xdotool and an X display")
class RealFocus(unittest.TestCase):
    def test_focused_window_or_clean_refusal(self) -> None:
        from mahiki.desktop_x11 import SubprocessRunner

        backend = X11Backend({}, runner=SubprocessRunner(), which=shutil.which)
        try:
            out = backend.focused_window()
        except DesktopUnavailable:
            self.skipTest("no window has focus on this display")
        self.assertIsInstance(out["title"], str)


@unittest.skipUnless(importlib.util.find_spec("pyatspi") is not None and os.environ.get("DISPLAY"),
                     "needs pyatspi and a running accessibility bus")
class RealAtspi(unittest.TestCase):
    def test_registry_is_reachable(self) -> None:
        reader = AtspiReader()
        try:
            reader._load().Registry.getDesktop(0)
        except Exception:
            self.skipTest("AT-SPI registry is not reachable here")


class _NullJournal:
    def append(self, *args, **kwargs) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
