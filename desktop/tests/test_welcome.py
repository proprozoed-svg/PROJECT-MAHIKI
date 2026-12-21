"""First-run welcome and the approval card's exact-action view."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import Approval  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.approvals_view import ApprovalsView  # noqa: E402
from mahiki_desktop.views.welcome import CAN_DO, NOT_YET, WelcomeDialog  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def _texts(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class WelcomeTests(unittest.TestCase):
    def test_the_welcome_says_what_works_and_what_is_not_built(self):
        dialog = WelcomeDialog()
        texts = _texts(dialog)
        self.assertIn("What you can do now", texts)
        self.assertIn("Not built yet", texts)
        self.assertTrue(any("Approve runs that one action once" in t for t in texts))
        self.assertTrue(any("off by default" in t for t in texts), "voice must say its engine is optional and off")
        self.assertTrue(any("Windows and macOS are not tested" in t for t in texts))
        self.assertEqual(len(CAN_DO), 9)
        self.assertEqual(len(NOT_YET), 9)

    def test_the_welcome_opens_once_and_closing_it_marks_it_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = make_qsettings(os.path.join(tmp, "s.ini"))
            win = MainWindow(qs, runner=SyncRunner(), mock=True)
            win.key_prompt = TEST_KEY_PROMPT
            win._maybe_welcome()
            self.assertTrue(win._welcome.isVisible(), "the welcome opens on the first sign-in")
            win._welcome.accept()
            self.assertTrue(bool(qs.value("welcome/seen", False, type=bool)))

            again = MainWindow(qs, runner=SyncRunner(), mock=True)

            again.key_prompt = TEST_KEY_PROMPT
            again._maybe_welcome()
            self.assertFalse(hasattr(again, "_welcome"), "a second run does not show it again")


class ApprovalCardTests(unittest.TestCase):
    def test_the_card_shows_the_exact_action_and_what_each_button_does(self):
        view = ApprovalsView()
        view.show_pending([Approval(1, "t1", "fs.delete", 3, "delete notes/todo.md")])
        texts = _texts(view)
        self.assertIn("delete notes/todo.md", texts)
        self.assertTrue(any("This is the only thing that will run" in t for t in texts))
        self.assertTrue(any("Approve runs this one action once. Deny stops it, and nothing runs." in t for t in texts))


if __name__ == "__main__":
    unittest.main()
