"""UI tests on Qt's offscreen platform. Backend calls run on the calling thread (SyncRunner)."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import LOCKED, SERVER_DOWN, SESSION_ENDED, ApiError, Reply  # noqa: E402
from mahiki_desktop.health import FakeProbe, pull_command  # noqa: E402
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
    win.key_prompt = TEST_KEY_PROMPT
    if name and sign_in:
        win.sign_in.name.setText(name)
        win.sign_in.key.setText("test-key-123")
        win.sign_in._submit()
    return win


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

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


class FirstRunAndErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_server_down_shows_banner_with_the_fix(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=False)
        win.check_health()
        self.assertFalse(win.notice.isHidden())
        self.assertIn("not running", win.notice.message.text())
        self.assertEqual(win.notice.command.text(), "python -m mahiki serve")
        win.close()

    def test_everything_ready_hides_the_banner(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b", "qwen2.5-coder:7b", "phi4-mini"})
        win.check_health()
        self.assertTrue(win.notice.isHidden())
        win.close()

    def test_models_screen_lists_status_and_copy_buttons(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b", "phi4-mini"})
        win.nav.setCurrentRow(NAV.index("Models"))
        view = win.models_view
        texts = {w.text() for w in view._grid_host.findChildren(QLabel)}
        self.assertIn("Installed", texts)
        self.assertIn("Missing", texts)
        self.assertIn("Nothing to download", texts)
        copy_buttons = [b for b in view._grid_host.findChildren(QPushButton) if b.text() == "Copy command"]
        self.assertEqual(len(copy_buttons), 1)  # only the missing model needs a download
        copy_buttons[0].click()
        self.assertEqual(QApplication.clipboard().text(), pull_command("qwen2.5-coder:7b"))
        win.close()

    def test_notice_copy_button_copies_the_command(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=True, ollama_running=False)
        win.check_health()
        win.notice.copy.click()
        self.assertEqual(QApplication.clipboard().text(), "ollama serve")
        self.assertEqual(win.notice.copy.text(), "Copied")
        win.close()

    def test_failed_chat_names_the_fix_when_ollama_is_down(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=True, ollama_running=False)
        win.api.chat = lambda text, cid="": Reply("t", "study", "failed",
                                          "I could not finish this one. Reason: model error: ModelError")
        win.nav.setCurrentRow(NAV.index("Chat"))
        win.chat.input.setPlainText("hello")
        win.chat._submit()
        self.assertFalse(win.notice.isHidden())
        self.assertIn("Ollama is not running", win.notice.message.text())
        self.assertEqual(win.notice.command.text(), "ollama serve")
        win.close()

    def test_failed_chat_names_the_missing_model(self):
        win = make_window(self.tmp.name, name="Asha")
        win.probe = FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b"})
        win.api.chat = lambda text, cid="": Reply("t", "study", "failed", "Reason: model error: ModelError")
        win.chat.input.setPlainText("hello")
        win.chat._submit()
        self.assertEqual(win.notice.command.text(), "ollama pull qwen2.5-coder:7b")
        win.close()

    def test_server_down_at_sign_in_is_a_plain_sentence(self):
        win = make_window(self.tmp.name)

        def refuse(name, key):
            raise ApiError(SERVER_DOWN)
        win.api.login = refuse
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-1")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertIn("python -m mahiki serve", win.sign_in.error.text())
        win.close()


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_expired_session_keeps_the_typed_message(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Chat"))

        def expired(text, cid=""):
            raise ApiError(SESSION_ENDED, status=401)
        win.api.chat = expired
        win.chat.input.setPlainText("summarise my week")
        win.chat._submit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertIn("It is kept", win.sign_in.error.text())
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-123456")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 1)
        self.assertEqual(win.chat.input.toPlainText(), "summarise my week")
        win.close()

    def test_sign_out_on_purpose_takes_the_draft_away(self):
        win = make_window(self.tmp.name, name="Asha")
        win._draft = "private draft"
        win.settings_view.sign_out.emit()
        self.assertEqual(win._draft, "")
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-123456")
        win.sign_in._submit()
        self.assertEqual(win.chat.input.toPlainText(), "")
        win.close()

    def test_locked_name_shows_the_wait_message(self):
        win = make_window(self.tmp.name)

        def locked(name, key):
            raise ApiError(LOCKED, status=429)
        win.api.login = locked
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-1")
        win.sign_in._submit()
        self.assertEqual(win.root.currentIndex(), 0)
        self.assertIn("Wait 15 minutes", win.sign_in.error.text())
        win.close()


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_send_open_and_delete_with_confirm(self):
        win = make_window(self.tmp.name, name="Asha")
        win.nav.setCurrentRow(NAV.index("Chat"))
        win.chat.panel.new_button.click()
        self.assertTrue(win._cid)
        win.chat.input.setPlainText("explain Newton's second law")
        win.chat._submit()
        titles = [win.chat.panel.list.item(i).text() for i in range(win.chat.panel.list.count())]
        self.assertIn("explain Newton's second law", titles)

        other = win.api.new_conversation()  # an empty chat, listed as "New chat"
        win.refresh_conversations()
        panel = win.chat.panel

        def item_for(title):  # look items up at use: a refresh replaces them
            return next(panel.list.item(i) for i in range(panel.list.count()) if panel.list.item(i).text() == title)

        panel.list.itemActivated.emit(item_for("explain Newton's second law"))
        self.assertIn("explain Newton", win.chat.transcript.toPlainText())

        panel.list.setCurrentItem(item_for("New chat"))
        before = win.chat.panel.list.count()
        win._confirm_delete = lambda: False  # the person says No
        win.chat.panel.delete_button.click()
        self.assertEqual(win.chat.panel.list.count(), before)
        win._confirm_delete = lambda: True
        win.chat.panel.delete_button.click()
        self.assertEqual(win.chat.panel.list.count(), before - 1)
        self.assertNotIn(other, [win.chat.panel.selected_id()])
        win.close()

    def test_delete_is_off_until_a_chat_is_selected(self):
        win = make_window(self.tmp.name, name="Asha")
        win.refresh_conversations()
        win.chat.panel.list.clearSelection()
        win.chat.panel.list.setCurrentRow(-1)
        self.assertFalse(win.chat.panel.delete_button.isEnabled())
        win.close()

    def test_sidebar_controls_have_plain_names(self):
        win = make_window(self.tmp.name, name="Asha")
        self.assertEqual(win.chat.panel.new_button.accessibleName(), "Start a new chat")
        self.assertEqual(win.chat.panel.delete_button.accessibleName(), "Delete the selected chat")
        self.assertEqual(win.chat.panel.list.accessibleName(), "Your chats")
        win.close()


if __name__ == "__main__":
    unittest.main()
