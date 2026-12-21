"""Address checks and plain text. Server and model text must never render as markup."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import Approval, Reply  # noqa: E402
from mahiki_desktop.health import Notice  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.urls import check_url  # noqa: E402
from mahiki_desktop.views.approvals_view import ApprovalsView  # noqa: E402
from mahiki_desktop.views.chat import ChatView  # noqa: E402
from mahiki_desktop.views.models_view import ModelsView  # noqa: E402
from mahiki_desktop.views.notice import NoticeBar  # noqa: E402
from mahiki_desktop.health import ModelRow  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


class AddressTests(unittest.TestCase):
    def test_the_evil_look_alike_host_is_not_localhost(self):
        check = check_url("http://localhost.evil.example:8765")
        self.assertFalse(check.ok)
        self.assertFalse(check.loopback)
        self.assertIn("not this computer", check.message)

    def test_remote_https_is_allowed_with_a_warning_that_names_the_host(self):
        check = check_url("https://localhost.evil.example")
        self.assertTrue(check.ok)
        self.assertFalse(check.loopback)
        self.assertIn("localhost.evil.example", check.message)
        self.assertIn("Warning", check.message)

    def test_plain_http_to_another_computer_is_refused(self):
        self.assertFalse(check_url("http://example.com").ok)
        self.assertFalse(check_url("http://10.0.0.5:8765").ok)

    def test_this_computer_is_fine_on_http(self):
        for url in ("http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765"):
            check = check_url(url)
            self.assertTrue(check.ok, url)
            self.assertTrue(check.loopback, url)
            self.assertEqual(check.message, "")

    def test_user_names_paths_and_bad_ports_are_refused(self):
        for url in ("http://user:pass@localhost:8765", "http://localhost@evil.example",
                    "http://localhost:99999", "http://localhost:port", "ftp://localhost",
                    "localhost:8765", "http://localhost:8765/api", "http://localhost?x=1", "", "   "):
            self.assertFalse(check_url(url).ok, url)


class SettingsRefusesBadAddressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_saving_the_evil_host_changes_nothing(self):
        qs = make_qsettings(os.path.join(self.tmp.name, "s.ini"))
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-1")
        win.sign_in._submit()
        win.nav.setCurrentRow(NAV.index("Settings"))
        before = win.settings.server_url
        win.settings_view.server.setText("http://localhost.evil.example:8765")
        win.settings_view._save()
        self.assertEqual(win.settings.server_url, before)
        self.assertIn("not this computer", win.settings_view.error.text())
        win.close()

    def test_remote_https_shows_a_warning_when_saved(self):
        qs = make_qsettings(os.path.join(self.tmp.name, "s2.ini"))
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-1")
        win.sign_in._submit()
        win.nav.setCurrentRow(NAV.index("Settings"))
        win.settings_view.server.setText("https://mahiki.example.com")
        win.settings_view._save()
        self.assertIn("mahiki.example.com", win.settings_view.warning.text())
        self.assertEqual(win.settings.server_url, "https://mahiki.example.com")
        win.close()


class PlainTextTests(unittest.TestCase):
    TAGS = "<b>bold</b> <img src=x onerror=alert(1)> <a href='https://evil.example'>link</a>"

    def test_labels_are_plain_text_format(self):
        bar = NoticeBar()
        self.assertEqual(bar.message.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(bar.command.textFormat(), Qt.TextFormat.PlainText)

    def test_notice_shows_tags_as_text(self):
        bar = NoticeBar()
        bar.show_notice(Notice(self.TAGS, self.TAGS))
        self.assertEqual(bar.message.text(), self.TAGS)
        self.assertEqual(bar.command.text(), self.TAGS)

    def test_approval_action_with_tags_is_shown_exactly(self):
        view = ApprovalsView()
        view.show_pending([Approval(1, "t", "fs.delete", 3, self.TAGS)])
        labels = [w.text() for w in view.findChildren(QLabel)]
        self.assertIn(self.TAGS, labels)
        for w in view.findChildren(QLabel):
            self.assertEqual(w.textFormat(), Qt.TextFormat.PlainText)

    def test_model_names_with_tags_are_plain(self):
        view = ModelsView()
        view.show_state(True, True, [ModelRow("chat", self.TAGS, "missing", "ollama pull x")])
        names = [w.text() for w in view.findChildren(QLabel)]
        self.assertIn(self.TAGS, names)

    def test_chat_escapes_reply_text(self):
        chat = ChatView()
        chat.add_message("Mahiki", self.TAGS)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", chat.transcript.toHtml())
        self.assertIn("<b>bold</b>", chat.transcript.toPlainText())

    def test_window_reply_with_tags_stays_text(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        win = MainWindow(make_qsettings(os.path.join(tmp.name, "s.ini")), runner=SyncRunner(), mock=True)
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-1")
        win.sign_in._submit()
        win.api.chat = lambda text, cid="": Reply("t", "study", "done", self.TAGS)
        win.chat.input.setPlainText("hello")
        win.chat._submit()
        self.assertIn("&lt;img", win.chat.transcript.toHtml())
        win.close()


if __name__ == "__main__":
    unittest.main()
