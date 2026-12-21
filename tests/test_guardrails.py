"""Never-grant list, desktop.json additions, secret-field redaction, and the repeat check.

Fake backends and fake pyatspi only. No real desktop is touched.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mahiki.background import TaskError, validate_new_task
from mahiki.desktop import NEVER_GRANT, DesktopTools, FakeBackend, clean_tree, focus_matches
from mahiki.desktop_x11 import AtspiReader, ConfigError, extra_blocklist, load_config
from mahiki.gateway import Denied

from tests.test_screen_read import FakeAtspi, Node


class _NullJournal:
    def append(self, *args, **kwargs) -> None:
        pass


def tools(backend=None, blocklist=()):
    backend = backend or FakeBackend()
    desktop = DesktopTools(backend, dry_run=False, blocklist=blocklist)
    return backend, desktop, desktop.handlers("u", _NullJournal(), frozenset({"Terminal", "Notes"}))


class NeverGrant(unittest.TestCase):
    def test_list_hides_blocked_windows_and_counts_them(self) -> None:
        _, _, h = tools(FakeBackend(["Notes", "1Password", "Terminal - bash", "PayPal Home"]))
        out = h["screen.list_windows"]({})
        self.assertEqual(out, {"windows": ["Notes"], "hidden": 3})

    def test_whole_words_only(self) -> None:
        _, desktop, _ = tools()
        self.assertIsNone(desktop.blocked_by("purchase orders"))  # contains "chase" but not as a word
        self.assertIsNotNone(desktop.blocked_by("Chase Bank"))
        self.assertIsNotNone(desktop.blocked_by("my bash notes"))

    def test_focus_on_a_blocked_window_is_refused_by_name_or_title(self) -> None:
        backend = FakeBackend()
        backend.focus = {"app": "keepassxc", "title": "Vault", "pid": 5}
        _, _, h = tools(backend)
        with self.assertRaises(Denied):
            h["screen.focused_window"]({})
        backend.focus = {"app": "editor", "title": "Mail - Chase bank", "pid": 6}
        with self.assertRaises(Denied):
            h["screen.focused_window"]({})
        backend.focus = {"app": "editor", "title": "purchase orders", "pid": 7}
        self.assertEqual(h["screen.focused_window"]({})["title"], "purchase orders")

    def test_focus_check_never_matches_a_blocked_window(self) -> None:
        backend = FakeBackend()
        backend.focus = {"app": "keepassxc", "title": "Vault", "pid": 5}
        desktop = DesktopTools(backend)
        self.assertFalse(desktop.focus_matches({"app": "keepassxc"}))
        self.assertFalse(focus_matches(backend, {"app": "keepassxc"}, blocked=desktop))

    def test_read_tree_refuses_a_blocked_window_even_if_the_tree_exists(self) -> None:
        backend = FakeBackend(["1Password"])
        backend.trees["1Password"] = [{"depth": 0, "role": "frame", "name": "1Password"}]
        _, _, h = tools(backend)
        with self.assertRaises(Denied):
            h["screen.read_tree"]({"window": "1Password"})

    def test_app_open_refuses_a_blocked_app_before_anything_opens(self) -> None:
        backend = FakeBackend()
        _, _, h = tools(backend)
        with self.assertRaises(Denied):
            h["app.open"]({"name": "Terminal"})  # in scope, real run: still refused
        self.assertEqual(backend.opened, [])

    def test_owner_can_add_terms_but_not_remove_built_ins(self) -> None:
        _, desktop, _ = tools(blocklist=("Acme Vault",))
        self.assertIsNotNone(desktop.blocked_by("acme vault login"))
        self.assertIsNotNone(desktop.blocked_by("1Password"))  # still on the list
        for term in NEVER_GRANT:
            self.assertIsNotNone(desktop.blocked_by(term), term)


class ConfigFile(unittest.TestCase):
    def write(self, data) -> Path:
        d = tempfile.mkdtemp()
        path = Path(d) / "desktop.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_accessibility_is_an_allowed_setting(self) -> None:
        # Regression: this key was rejected as unknown before.
        self.assertTrue(load_config(self.write({"enabled": True, "accessibility": True}))["accessibility"])

    def test_blocklist_is_read_even_when_desktop_is_off(self) -> None:
        self.assertEqual(extra_blocklist(self.write({"enabled": False, "blocklist": ["Acme Vault"]})),
                         ("Acme Vault",))

    def test_bad_blocklist_and_accessibility_are_refused(self) -> None:
        bad = [
            {"blocklist": "Acme"},
            {"blocklist": ["x" * 65]},
            {"blocklist": ["line\nbreak"]},
            {"blocklist": [""]},
            {"blocklist": ["a"] * 101},
            {"accessibility": "yes"},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ConfigError):
                load_config(self.write(data))


class Redaction(unittest.TestCase):
    def test_clean_tree_redacts_secret_roles(self) -> None:
        raw = {"window": "Login", "nodes": [
            {"depth": 0, "role": "password text", "name": "hunter2"},
            {"depth": 0, "role": "secure input", "name": "123456"},
            {"depth": 0, "role": "text", "name": "visible"},
        ]}
        names = [n["name"] for n in clean_tree(raw, 3, 10)["nodes"]]
        self.assertEqual(names, ["[redacted]", "[redacted]", "visible"])

    def test_atspi_never_reads_the_name_of_a_secret_field(self) -> None:
        class Secret(Node):
            @property
            def name(self):
                raise AssertionError("the secret's name was read")

            @name.setter
            def name(self, value):
                self._hidden = value

        frame = Node("frame", "Login", [Secret("password text", "hunter2"), Node("label", "Email")])
        apps = FakeAtspi([Node("application", "login-app", [frame])])
        out = AtspiReader(lambda: apps).read_tree("Login", 2, 10)
        self.assertEqual([n["name"] for n in out["nodes"]], ["Login", "[redacted]", "Email"])


class RepeatCheck(unittest.TestCase):
    def step(self, n: int) -> dict:
        return {"tool": "fs.write", "args": {"path": f"f{n}.txt", "content": "x"}}

    def body(self, steps: list[dict]) -> dict:
        return {"goal": "g", "steps": steps, "grants": ["fs.write"]}

    def test_three_identical_steps_in_a_row_are_refused(self) -> None:
        with self.assertRaises(TaskError):
            validate_new_task(self.body([self.step(1)] * 3))

    def test_two_identical_then_a_different_step_is_allowed(self) -> None:
        clean = validate_new_task(self.body([self.step(1), self.step(1), self.step(2)]))
        self.assertEqual(len(clean["steps"]), 3)

    def test_identical_steps_split_apart_are_allowed(self) -> None:
        clean = validate_new_task(self.body([self.step(1), self.step(2), self.step(1), self.step(2)]))
        self.assertEqual(len(clean["steps"]), 4)


if __name__ == "__main__":
    unittest.main()
