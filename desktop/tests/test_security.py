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


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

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
        win.key_prompt = TEST_KEY_PROMPT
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
        win.key_prompt = TEST_KEY_PROMPT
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
        win.key_prompt = TEST_KEY_PROMPT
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


# --- red-team fixes: redirects, reply size, saved addresses, copied commands, packaging ----------------

import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

from mahiki_desktop.api import HttpApi, MAX_REPLY_BYTES  # noqa: E402
from mahiki_desktop.health import pull_command  # noqa: E402
from mahiki_desktop.store import load_settings, make_qsettings as _qs  # noqa: E402
from mahiki_desktop.views.notice import copy_to_clipboard  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class RequestSafetyTests(unittest.TestCase):
    def setUp(self):
        self.seen = []  # every request the target server receives, with its Authorization header
        seen = self.seen

        class Target(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"facts": []}')

        self.target = _serve(Target)
        target_url = f"http://127.0.0.1:{self.target.server_address[1]}"

        class Redirector(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target_url + "/api/v1/memory")
                self.end_headers()

        self.redirector = _serve(Redirector)

        class Huge(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                body = b"[" + b" " * (MAX_REPLY_BYTES + 10) + b"]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.huge = _serve(Huge)

    def tearDown(self):
        for s in (self.target, self.redirector, self.huge):
            s.shutdown()
            s.server_close()

    def _api(self, server):
        api = HttpApi(f"http://127.0.0.1:{server.server_address[1]}", device_key="dk_test_device_1")
        api._token = "t_secret_for_test"  # a Bearer token the redirect must not carry away
        return api

    def test_redirect_is_refused_and_the_token_never_reaches_the_other_host(self):
        from mahiki_desktop.api import ApiError
        with self.assertRaises(ApiError) as caught:
            self._api(self.redirector).facts()
        self.assertEqual(caught.exception.status, 302)
        self.assertIn("refused", str(caught.exception))
        self.assertEqual(self.seen, [], "the redirect target must receive no request, token or not")

    def test_reply_bigger_than_the_cap_is_refused(self):
        from mahiki_desktop.api import ApiError
        with self.assertRaises(ApiError) as caught:
            self._api(self.huge).facts()
        self.assertIn("more data", str(caught.exception))

    def test_plain_http_to_a_remote_host_is_refused_before_any_connection(self):
        from mahiki_desktop.api import ApiError
        api = HttpApi("http://192.0.2.10:8765", device_key="dk_test_device_1")  # TEST-NET address: nothing here may be contacted
        api._token = "t_secret_for_test"
        with self.assertRaises(ApiError) as caught:
            api.facts()
        self.assertIn("https", str(caught.exception))


class SavedAddressTests(unittest.TestCase):
    def test_a_saved_remote_plain_http_server_is_replaced_on_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = _qs(os.path.join(tmp, "s.ini"))
            qs.setValue("server/url", "http://203.0.113.9:8765")
            s = load_settings(qs)
            self.assertEqual(s.server_url, "http://127.0.0.1:8765")
            self.assertIn("refused", s.extra["notice"])

    def test_a_saved_local_server_is_kept_without_a_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = _qs(os.path.join(tmp, "s.ini"))
            qs.setValue("server/url", "http://localhost:9000")
            s = load_settings(qs)
            self.assertEqual(s.server_url, "http://localhost:9000")
            self.assertNotIn("notice", s.extra)


class CopiedTextTests(unittest.TestCase):
    def test_a_model_name_with_shell_text_gives_no_command(self):
        self.assertEqual(pull_command("qwen; rm -rf ~"), "")
        self.assertEqual(pull_command("qwen\nrm -rf ~"), "")
        self.assertEqual(pull_command(""), "")
        self.assertEqual(pull_command("qwen2.5-coder:7b"), "ollama pull qwen2.5-coder:7b")

    def test_clipboard_refuses_text_with_control_characters(self):
        before = APP.clipboard().text()
        self.assertFalse(copy_to_clipboard("ollama pull phi4-mini\nrm -rf ~"))
        self.assertEqual(APP.clipboard().text(), before)

    def test_clipboard_copies_a_plain_command(self):
        self.assertTrue(copy_to_clipboard("ollama pull phi4-mini"))
        self.assertEqual(APP.clipboard().text(), "ollama pull phi4-mini")


class PackagingTests(unittest.TestCase):
    def test_the_desktop_dependency_is_pinned(self):
        with open(os.path.join(ROOT, "desktop", "requirements.txt"), encoding="utf-8") as fh:
            pins = [line.strip() for line in fh if line.strip() and not line.startswith("#")]
        self.assertTrue(pins and all("==" in p for p in pins), pins)

    def test_ci_reads_only_repository_contents(self):
        with open(os.path.join(ROOT, ".github", "workflows", "test.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("permissions:\n  contents: read", text)
        self.assertNotIn("write", text)

    def test_the_local_web_ui_is_gone(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "mahiki", "web.py")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "mahiki", "web_page.py")))
        with open(os.path.join(ROOT, "mahiki", "__main__.py"), encoding="utf-8") as fh:
            self.assertNotIn("--web", fh.read())
