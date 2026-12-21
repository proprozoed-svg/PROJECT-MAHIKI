"""UI tests on Qt's offscreen platform. Backend calls run on the calling thread (SyncRunner)."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.sign_in import SignInView  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def make_window(tmpdir, name="", sign_in=True):
    """sign_in=True signs in through the form (mock accepts any key), so the app is shown."""
    qs = make_qsettings(os.path.join(tmpdir, "s.ini"))
    if name:
        qs.setValue("user/name", name)
    win = MainWindow(qs, runner=SyncRunner(), mock=True)
    if name and sign_in:
        win.sign_in.name.setText(name)
        win.sign_in.key.setText("test-key-123")
        win.sign_in._submit()
    return win


class SignInTests(unittest.TestCase):
    def test_empty_name_is_refused(self):
        view = SignInView()
        got = []
        view.signed_in.connect(lambda *a: got.append(a))
        view._submit()
        self.assertEqual(got, [])
        self.assertIn("first", view.error.text())

    def test_missing_key_is_refused(self):
        view = SignInView()
        got = []
        view.signed_in.connect(lambda *a: got.append(a))
        view.name.setText("Asha")
        view._submit()
        self.assertEqual(got, [])
        self.assertIn("key", view.error.text())

    def test_name_and_key_are_emitted_and_key_is_cleared(self):
        view = SignInView()
        got = []
        view.signed_in.connect(lambda *a: got.append(a))
        view.name.setText("  Asha K ")
        view.key.setText("s3cret-key")
        view._submit()
        self.assertEqual(got, [("Asha K", "s3cret-key")])
        self.assertEqual(view.key.text(), "")

    def test_key_is_hidden_on_screen(self):
        view = SignInView()
        self.assertEqual(view.key.echoMode(), QLineEdit.EchoMode.Password)

    def test_symbols_are_refused(self):
        view = SignInView()
        view.name.setText("<b>x</b>")
        view.key.setText("k")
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
        win.sign_in.key.setText("k-123456")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 1)
        self.assertEqual(win.settings.user_name, "Asha")
        win.close()

    def test_saved_name_is_prefilled_but_sign_in_still_shows(self):
        win = make_window(self.tmp.name, name="Asha", sign_in=False)
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertEqual(win.sign_in.name.text(), "Asha")
        win.close()

    def test_key_is_never_saved(self):
        win = make_window(self.tmp.name)
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("very-secret-key")
        win.sign_in._submit()
        win.close()
        with open(os.path.join(self.tmp.name, "s.ini")) as fh:
            self.assertNotIn("very-secret-key", fh.read())

    def test_refused_login_stays_on_sign_in(self):
        win = make_window(self.tmp.name)
        win.api.login = lambda name, key: False  # stands in for a server refusal
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("wrong")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertIn("do not match", win.sign_in.error.text())
        win.close()

    def test_chat_shows_reply_plan_and_approval(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(0)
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

    def test_rules_load_and_save_through_the_api(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Settings"))
        win.settings_view.rules.setPlainText("Short bullets.")
        win.settings_view.rules_save.click()
        self.assertEqual(win.api.get_rules(), "Short bullets.")
        win.close()

    def test_sign_out_returns_to_sign_in(self):
        win = make_window(self.tmp.name, name="Asha")
        win.settings_view.sign_out.emit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertEqual(win.settings.user_name, "")
        self.assertEqual(win.sign_in.name.text(), "")
        win.close()

    def test_keyboard_shortcut_switches_section_action_exists(self):
        win = make_window(self.tmp.name, name="Asha")
        shortcuts = {a.shortcut().toString() for a in win.actions()}
        self.assertIn("Ctrl+3", shortcuts)
        win.close()


if __name__ == "__main__":
    unittest.main()
