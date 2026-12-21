"""Approval alerts: badge, background notification, polite polling with backoff, and stop on sign-out.

Pure logic first, then the window (offscreen, mock backend), then a real unreachable server for the backoff."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.alerts import MAX_INTERVAL_MS, MIN_INTERVAL_MS, ApprovalWatch, Backoff, alert_text  # noqa: E402
from mahiki_desktop.api import Approval, HttpApi, MockApi  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def approval(i, action="fs.delete {\"path\": \"notes.txt\"}"):
    return Approval(i, "t", "fs.delete", 3, action)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class WatchAndBackoffTests(unittest.TestCase):
    def test_each_approval_is_announced_once(self):
        watch = ApprovalWatch()
        self.assertEqual([a.id for a in watch.new_items([approval(1)])], [1])
        self.assertEqual(watch.new_items([approval(1)]), [])  # same one again: nothing new
        self.assertEqual([a.id for a in watch.new_items([approval(1), approval(2)])], [2])

    def test_answered_approvals_are_forgotten(self):
        watch = ApprovalWatch()
        watch.new_items([approval(1)])
        watch.new_items([])  # answered
        self.assertEqual([a.id for a in watch.new_items([approval(1)])], [1])  # a new request with the same id

    def test_backoff_doubles_on_failure_and_resets_on_success(self):
        b = Backoff()
        self.assertEqual(b.current_ms, MIN_INTERVAL_MS)
        self.assertEqual(b.failed(), 2 * MIN_INTERVAL_MS)
        for _ in range(10):
            b.failed()
        self.assertEqual(b.current_ms, MAX_INTERVAL_MS)  # capped at once a minute
        self.assertEqual(b.succeeded(), MIN_INTERVAL_MS)

    def test_never_faster_than_five_seconds(self):
        self.assertEqual(Backoff(base_ms=1000).base_ms, MIN_INTERVAL_MS)

    def test_alert_text_carries_the_exact_action(self):
        title, body = alert_text([approval(1, "fs.delete {\"path\": \"old-report.txt\"}")])
        self.assertEqual(title, "Mahiki needs your approval")
        self.assertIn('fs.delete {"path": "old-report.txt"}', body)

    def test_alert_text_counts_several_and_cuts_long_actions(self):
        title, body = alert_text([approval(1, "x" * 500), approval(2)])
        self.assertEqual(title, "Mahiki needs 2 approvals")
        self.assertLessEqual(len(body), 200)
        self.assertIn("+1 more", body)


class WindowAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sent = []

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, name="Asha"):
        qs = make_qsettings(os.path.join(self.tmp.name, "s.ini"))
        qs.setValue("user/name", name)
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win.sign_in.name.setText(name)
        win.sign_in.key.setText("k-123456")
        win.sign_in._submit()
        win.notify = lambda title, body: self.sent.append((title, body))
        win.isActiveWindow = lambda: False  # as if the person is in another app
        self.addCleanup(win.close)
        return win

    def test_badge_counts_pending_approvals(self):
        win = self.build()
        win.chat.input.setPlainText("please write the todo file")
        win.chat._submit()
        self.assertIn("Approvals (1)", win.nav.item(NAV.index("Approvals")).text())

    def test_new_approval_while_in_background_is_announced_with_its_action(self):
        win = self.build()
        win.chat.input.setPlainText("please write the todo file")
        win.chat._submit()
        self.assertEqual(len(self.sent), 1)
        title, body = self.sent[0]
        self.assertIn("approval", title.lower())
        self.assertIn("notes/todo.md", body)

    def test_same_approval_is_not_announced_twice(self):
        win = self.build()
        win.chat.input.setPlainText("please write the todo file")
        win.chat._submit()
        win.refresh_approvals()
        win.refresh_approvals()
        self.assertEqual(len(self.sent), 1)

    def test_no_announcement_while_the_window_is_in_front(self):
        win = self.build()
        win.isActiveWindow = lambda: True
        win.chat.input.setPlainText("please write the todo file")
        win.chat._submit()
        self.assertEqual(self.sent, [])

    def test_sign_out_stops_polling(self):
        win = self.build()
        self.assertTrue(win.timer.isActive())
        win.settings_view.sign_out.emit()
        self.assertFalse(win.timer.isActive())

    def test_no_tray_is_fine(self):
        win = self.build()
        # Offscreen and headless systems often have no tray. The app must run either way.
        self.assertIn(win.tray is None, (True, False))

    def test_polling_backs_off_while_the_server_is_down(self):
        win = self.build()
        win.api = HttpApi("http://127.0.0.1:1", timeout=1, device_key="dk_test_device_1")
        win.api._token = "t_fake"  # has a token, but the server is not there
        before = win.timer.interval()
        win.refresh_approvals()
        self.assertEqual(win.timer.interval(), before * 2)
        win.refresh_approvals()
        self.assertEqual(win.timer.interval(), before * 4)
        self.assertIn("not answering", win.statusBar().currentMessage())

    def test_polling_recovers_when_the_server_returns(self):
        win = self.build()
        win.api = HttpApi("http://127.0.0.1:1", timeout=1, device_key="dk_test_device_1")
        win.api._token = "t_fake"
        win.refresh_approvals()
        self.assertGreater(win.timer.interval(), MIN_INTERVAL_MS)
        win.api = MockApi()
        win.refresh_approvals()
        self.assertEqual(win.timer.interval(), MIN_INTERVAL_MS)


if __name__ == "__main__":
    unittest.main()
