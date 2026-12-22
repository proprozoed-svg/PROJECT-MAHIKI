"""Tasks detail: dry-run output and journal lines, shown for each task."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import TaskLogLine  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.tasks_view import dry_run_output  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class DryRunOutputTests(unittest.TestCase):
    def test_only_the_dry_run_lines_are_the_dry_run_output(self):
        log = [TaskLogLine("t1", "created", "dry run"),
               TaskLogLine("t1", "dry_run", "would run fs.read (tier 0)"),
               TaskLogLine("t1", "dry_run", "would run fs.read (tier 0) again"),
               TaskLogLine("t1", "done", "")]
        self.assertEqual(dry_run_output(log), ["would run fs.read (tier 0)", "would run fs.read (tier 0) again"])

    def test_a_live_task_has_no_dry_run_output(self):
        self.assertEqual(dry_run_output([TaskLogLine("t1", "step_done", "")]), [])


class TasksDetailWindowTests(unittest.TestCase):
    def test_the_detail_pane_shows_dry_run_output_and_journal_lines_for_the_selected_task(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        task = win.api.create_task("read two files", [{"tool": "fs.read", "args": {"path": "a.txt"}},
                                                      {"tool": "fs.read", "args": {"path": "b.txt"}}],
                                   ["fs.read"], True)
        win.tasks_view.expect(task.id)  # the user selected this task; its reply fills the pane
        win.tasks_view.show_task(task)
        dry = [win.tasks_view.dry_output.item(i).text() for i in range(win.tasks_view.dry_output.count())]
        self.assertEqual(dry, dry_run_output(task.log) or ["No dry-run output for this task."])
        self.assertEqual(win.tasks_view.log.count(), len(task.log), "journal lines are the task's own log")

    def test_a_live_task_says_it_has_no_dry_run_output(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        task = win.api.create_task("read a file", [{"tool": "fs.read", "args": {"path": "a.txt"}}],
                                   ["fs.read"], False)
        win.tasks_view.expect(task.id)  # the user selected this task; its reply fills the pane
        win.tasks_view.show_task(task)
        self.assertEqual(win.tasks_view.dry_output.item(0).text(), "No dry-run output for this task.")


if __name__ == "__main__":
    unittest.main()
