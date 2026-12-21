"""'Report a problem': the text never holds a key, a token or chat content."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.report import MAX_STATUS_LINES, build_report, scrub  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.notice import copy_report  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)
TYPED_KEY = "k_TypedKeyForTest9876543210"
TOKEN = "t_SessionTokenForTest1234567890"


def _report(status_lines, secrets=()):
    return build_report(app_version="0.1.0", python_version="3.13", platform_text="Linux",
                        qt_version="6.12", server_url="http://127.0.0.1:8765", server_api="v1",
                        status_lines=status_lines, secrets=secrets)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class ReportTests(unittest.TestCase):
    def test_the_report_never_contains_a_key_or_token_even_if_one_reached_a_status_line(self):
        lines = ["Signed in.", f"oops {TYPED_KEY} in a line", f"token {TOKEN} leaked", "k_ABCDEFGH12345678 also"]
        text = _report(lines, secrets=[TYPED_KEY, TOKEN])
        self.assertNotIn(TYPED_KEY, text)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("k_ABCDEFGH12345678", text)
        self.assertIn("[removed]", text)

    def test_the_report_holds_only_the_last_50_status_lines(self):
        lines = [f"status {i}" for i in range(60)]
        text = _report(lines)
        self.assertIn("status 59", text)
        self.assertNotIn("status 9\n", text)
        kept = [l for l in text.splitlines() if l.startswith("status ")]
        self.assertEqual(len(kept), MAX_STATUS_LINES)

    def test_the_header_says_what_is_and_is_not_known(self):
        text = _report(["ok"])
        self.assertIn("App version: 0.1.0", text)
        self.assertIn("Server version: not reported by GET /status", text)

    def test_scrub_caps_long_lines(self):
        self.assertEqual(len(scrub("x" * 1000)), 200)

    def test_copy_keeps_lines_and_drops_other_control_characters(self):
        self.assertTrue(copy_report("line one\nline two\tend\x07"))
        self.assertEqual(APP.clipboard().text(), "line one\nline two\tend")
        self.assertFalse(copy_report("\x07\x08"))


class ReportButtonTests(unittest.TestCase):
    def _window(self):
        tmp = tempfile.mkdtemp()
        qs = make_qsettings(os.path.join(tmp, "s.ini"))
        qs.setValue("welcome/seen", True)
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win._enter_app()
        return win

    def test_the_button_copies_a_report_without_the_typed_key_or_chat_text(self):
        win = self._window()
        win.sign_in.key.setText(TYPED_KEY)
        win.chat.input.setPlainText("my private note about the bank")
        win.chat._submit()
        win.settings_view.report.click()
        copied = APP.clipboard().text()
        self.assertIn("Mahiki problem report", copied)
        self.assertNotIn(TYPED_KEY, copied)
        self.assertNotIn("my private note about the bank", copied)
        self.assertIn("copied to the clipboard", win.settings_view.report_result.text())


if __name__ == "__main__":
    unittest.main()
