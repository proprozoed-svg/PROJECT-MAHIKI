"""UI tests on Qt's offscreen platform. Backend calls run on the calling thread (SyncRunner)."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.sign_in import SignInView  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def make_window(tmpdir, name=""):
    qs = make_qsettings(os.path.join(tmpdir, "s.ini"))
    if name:
        qs.setValue("user/name", name)
    return MainWindow(qs, runner=SyncRunner(), mock=True)


class SignInTests(unittest.TestCase):
    def test_empty_name_is_refused(self):
        view = SignInView()
        got = []
        view.signed_in.connect(got.append)
        view._submit()
        self.assertEqual(got, [])
        self.assertIn("first", view.error.text())

    def test_good_name_is_emitted(self):
        view = SignInView()
        got = []
        view.signed_in.connect(got.append)
        view.name.setText("  Asha K ")
        view._submit()
        self.assertEqual(got, ["Asha K"])

    def test_symbols_are_refused(self):
        view = SignInView()
        view.name.setText("<b>x</b>")
        view._submit()
        self.assertIn("Use letters", view.error.text())


class MainWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_starts_on_sign_in_then_enters_app(self):
        win = make_window(self.tmp.name)
        self.assertEqual(win.root.currentIndex(), 0)
        win.sign_in.name.setText("Asha")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 1)
        self.assertEqual(win.settings.user_name, "Asha")
        win.close()

    def test_remembered_user_skips_sign_in(self):
        win = make_window(self.tmp.name, name="Asha")
        self.assertEqual(win.root.currentIndex(), 1)
        win.close()

    def test_chat_shows_reply_plan_and_approval(self):
        win = make_window(self.tmp.name, name="Asha")
        win.chat.input.setPlainText("please write the todo file")
        win.chat._submit()
        html = win.chat.transcript.toHtml()
        self.assertIn("Waiting for your approval", html)
        self.assertEqual(win.plan.list.count(), 5)
        self.assertIn("Approvals (1)", win.nav.item(NAV.index("Approvals")).text())
        self.assertFalse(win.chat.busy)
        win.close()

    def test_approve_clears_the_queue(self):
        win = make_window(self.tmp.name, name="Asha")
        win.chat.input.setPlainText("write a file")
        win.chat._submit()
        win.approvals.decided.emit(win.api.pending()[0].id, True)
        self.assertEqual(win.api.pending(), [])
        self.assertEqual(win.nav.item(NAV.index("Approvals")).text(), "Approvals")
        win.close()

    def test_forget_removes_a_fact(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Memory"))
        before = win.memory.list.count()
        win.memory.list.setCurrentRow(0)
        win.memory._forget()
        self.assertEqual(win.memory.list.count(), before - 1)
        win.close()

    def test_bad_server_address_is_refused(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Settings"))
        win.settings_view.server.setText("ftp://example.com")
        win.settings_view._save()
        self.assertIn("https://", win.settings_view.error.text())
        win.close()

    def test_settings_are_saved_and_reloaded(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Settings"))
        win.settings_view.chat_model.setText("qwen3:8b")
        win.settings_view._save()
        win.close()
        again = make_window(self.tmp.name)
        self.assertEqual(again.settings.chat_model, "qwen3:8b")
        self.assertEqual(again.settings.user_name, "Asha")
        again.close()

    def test_sign_out_returns_to_sign_in(self):
        win = make_window(self.tmp.name, name="Asha")
        win.settings_view.sign_out.emit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertEqual(win.settings.user_name, "")
        win.close()

    def test_keyboard_shortcut_switches_section_action_exists(self):
        win = make_window(self.tmp.name, name="Asha")
        shortcuts = {a.shortcut().toString() for a in win.actions()}
        self.assertIn("Ctrl+3", shortcuts)
        win.close()


if __name__ == "__main__":
    unittest.main()
