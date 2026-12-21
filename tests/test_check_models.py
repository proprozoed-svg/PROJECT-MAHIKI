"""The Mac check script, tested against the fake local server (no Ollama needed)."""
import sys
import unittest
from pathlib import Path

from mahiki.adapters import LocalOpenAIAdapter
from tests.test_models import FakeLocalServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_models  # noqa: E402


class CheckModelsTests(unittest.TestCase):
    def setUp(self):
        self.srv = FakeLocalServer()
        self.lines = []

    def tearDown(self):
        self.srv.close()

    def test_all_models_answer_returns_zero(self):
        adapters = {
            "study": [LocalOpenAIAdapter(base_url=self.srv.url, model="qwen3.5:9b")],
            "coder": [LocalOpenAIAdapter(base_url=self.srv.url, model="qwen2.5-coder:7b")],
        }
        self.assertEqual(check_models.check(adapters, out=self.lines.append), 0)
        self.assertTrue(any("qwen2.5-coder:7b answered" in line for line in self.lines))

    def test_missing_server_returns_one_with_start_hint(self):
        adapters = {"study": [LocalOpenAIAdapter(base_url="http://127.0.0.1:1", model="qwen3.5:9b")]}
        self.assertEqual(check_models.check(adapters, out=self.lines.append), 1)
        self.assertTrue(any("ollama serve" in line for line in self.lines))

    def test_model_not_installed_prints_pull_command(self):
        class ServerUpModelMissing(LocalOpenAIAdapter):
            def healthy(self, timeout=2.0):  # server is up...
                return True

        self.srv.fail = True  # ...but the chat call fails, as it does for a model that is not pulled
        adapters = {"coder": [ServerUpModelMissing(base_url=self.srv.url, model="phi4-mini")]}
        self.assertEqual(check_models.check(adapters, out=self.lines.append), 1)
        self.assertTrue(any("ollama pull phi4-mini" in line for line in self.lines))


if __name__ == "__main__":
    unittest.main()
