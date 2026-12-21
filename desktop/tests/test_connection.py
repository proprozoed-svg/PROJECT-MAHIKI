"""Settings: local model route and Test connection (plain text result, nothing saved)."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import Settings  # noqa: E402
from mahiki_desktop.health import FakeProbe, connection_report  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.settings_view import SettingsView  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)

MODELS = {"chat": "qwen3.5:9b", "code": "qwen2.5-coder:7b"}


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class ReportTests(unittest.TestCase):
    def test_everything_down_says_how_to_start_each_part(self):
        text = connection_report(FakeProbe(server=False, ollama_running=False), "http://127.0.0.1:8765",
                                 "http://localhost:11434", MODELS)
        self.assertIn("Mahiki server: not reachable", text)
        self.assertIn("python -m mahiki serve", text)
        self.assertIn("Ollama: not running", text)
        self.assertIn("ollama serve", text)

    def test_missing_model_gets_its_pull_command_and_installed_one_is_plain(self):
        text = connection_report(FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b"}),
                                 "http://127.0.0.1:8765", "http://localhost:11434", MODELS)
        self.assertIn("Mahiki server: reachable", text)
        self.assertIn("Chat model qwen3.5:9b: installed.", text)
        self.assertIn("Code model qwen2.5-coder:7b: missing. Download it with: ollama pull qwen2.5-coder:7b", text)


class RouteTests(unittest.TestCase):
    def test_this_computer_fills_the_default_address_and_locks_the_field(self):
        view = SettingsView()
        view.load(Settings(ollama_url="http://192.168.1.20:11434"))
        self.assertEqual(view.route.currentIndex(), 1)
        self.assertTrue(view.ollama.isEnabled())
        view.route.setCurrentIndex(0)
        self.assertEqual(view.ollama.text(), Settings().ollama_url)
        self.assertFalse(view.ollama.isEnabled())

    def test_a_saved_default_address_shows_this_computer(self):
        view = SettingsView()
        view.load(Settings())
        self.assertEqual(view.route.currentIndex(), 0)
        self.assertFalse(view.ollama.isEnabled())


class TestButtonTests(unittest.TestCase):
    def _window(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win.probe = FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b"})
        win.settings_view.load(Settings())
        return win

    def test_a_remote_plain_http_address_is_refused_without_probing(self):
        win = self._window()
        win.settings_view.server.setText("http://192.0.2.10:8765")
        win.settings_view.test_button.click()
        self.assertIn("https", win.settings_view.test_result.text())

    def test_the_button_shows_a_plain_result_and_saves_nothing(self):
        win = self._window()
        before = win.qs.value("server/url", "", type=str)
        win.settings_view.test_button.click()
        result = win.settings_view.test_result.text()
        self.assertIn("Mahiki server: reachable", result)
        self.assertIn("Ollama: running", result)
        self.assertEqual(win.qs.value("server/url", "", type=str), before, "Test connection must not save")


if __name__ == "__main__":
    unittest.main()
