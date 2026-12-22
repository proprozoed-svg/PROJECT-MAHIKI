"""Gaps found on re-review: invisible characters in approvals, late replies after sign-out, probe input,
the safe-mode banner and the files the installed app must carry."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from mahiki_desktop.api import AuditSummary, Fact, Task, action_hash  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SessionRunner, SyncRunner  # noqa: E402
from mahiki_desktop.text import reveal  # noqa: E402
from mahiki_desktop.views.tasks_view import TasksView  # noqa: E402

app = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[2]


class RevealTest(unittest.TestCase):
    def test_direction_and_invisible_characters_are_shown(self):
        self.assertEqual(reveal("a\u202eb\u200bc\ufeff"), "a\\u202Eb\\u200Bc\\uFEFF")

    def test_hindi_joiners_and_newlines_stay(self):
        self.assertEqual(reveal("क\u094d\u200dष\n\tx"), "क\u094d\u200dष\n\tx")

    def test_task_pane_shows_marks_but_hashes_the_raw_action(self):
        raw = "fs.delete \u202etxt.exe"
        view = TasksView()
        task = Task("t", "g", "needs_approval", False, ("fs.delete",), raw)
        view.expect("t")
        view.show_task(task)
        self.assertIn("\\u202E", view.pending.text())
        self.assertEqual(action_hash(view.shown_action()), action_hash(raw))


class LaterRunner:
    """Holds replies until the test releases them."""

    def __init__(self):
        self.waiting = []

    def submit(self, fn, done, failed):
        self.waiting.append(lambda: done(fn()))

    submit_urgent = submit


class SessionTest(unittest.TestCase):
    def test_reply_from_before_a_new_session_is_dropped(self):
        inner, got = LaterRunner(), []
        runner = SessionRunner(inner)
        runner.submit(lambda: "old", got.append, got.append)
        runner.new_session()
        runner.submit(lambda: "new", got.append, got.append)
        for release in inner.waiting:
            release()
        self.assertEqual(got, ["new"])

    def _window(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return MainWindow(make_qsettings(os.path.join(tmp.name, "s.ini")), runner=SyncRunner(), mock=True)

    def test_sign_out_clears_the_last_users_data(self):
        win = self._window()
        win.memory.show_facts([Fact(1, "private", "chat")])
        win.tasks_view.show_tasks([Task("t", "private goal", "done", False, (), "")])
        win._sign_out()
        self.assertEqual((win.memory.list.count(), win.tasks_view.list.count()), (0, 0))

    def test_audit_without_safe_mode_keeps_the_banner(self):
        win = self._window()
        win._set_safe_mode(True)
        win._audit_loaded(AuditSummary())
        self.assertFalse(win.safe_bar.isHidden())


class PackagingTest(unittest.TestCase):
    def test_spec_carries_translations_and_keyring(self):
        spec = (ROOT / "packaging" / "desktop.spec").read_text(encoding="utf-8")
        self.assertIn('"translations", "*.qm"', spec)
        self.assertIn('"keyring"', spec)
        for script in ("build_desktop.sh", "build_desktop.ps1"):
            self.assertIn("desktop.spec", (ROOT / "packaging" / script).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
