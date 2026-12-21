"""Health checks and plain messages. HttpProbe runs against a small stub for the server and for Ollama."""
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mahiki_desktop.health import (SERVER_FIX, FakeProbe, HttpProbe, OllamaState, chat_failure_notice,
                                   has_model, health_notice, model_rows, pull_command)

MODELS = {"chat": "qwen3.5:9b", "code": "qwen2.5-coder:7b", "small": "phi4-mini"}


class RowTests(unittest.TestCase):
    def test_pull_command_is_the_exact_ollama_line(self):
        self.assertEqual(pull_command("qwen2.5-coder:7b"), "ollama pull qwen2.5-coder:7b")

    def test_installed_missing_and_unknown(self):
        state = OllamaState(True, frozenset({"qwen3.5:9b", "phi4-mini:latest"}))
        rows = {r.role: r for r in model_rows(MODELS, state)}
        self.assertEqual(rows["chat"].status, "installed")
        self.assertEqual(rows["small"].status, "installed")  # "phi4-mini" matches "phi4-mini:latest"
        self.assertEqual(rows["code"].status, "missing")
        self.assertEqual(rows["code"].command, "ollama pull qwen2.5-coder:7b")
        off = {r.status for r in model_rows(MODELS, OllamaState(False))}
        self.assertEqual(off, {"unknown"})

    def test_tag_must_match_when_given(self):
        self.assertFalse(has_model(frozenset({"qwen3.5:27b"}), "qwen3.5:9b"))
        self.assertTrue(has_model(frozenset({"phi4-mini:latest"}), "phi4-mini"))
        self.assertFalse(has_model(frozenset({"phi4-mini:latest"}), "phi4-mini:3b"))


class NoticeTests(unittest.TestCase):
    def test_server_down_names_the_fix(self):
        notice = health_notice(False, OllamaState(True), MODELS)
        self.assertIn("not running", notice.message)
        self.assertEqual(notice.command, SERVER_FIX)

    def test_ollama_down_names_the_fix(self):
        notice = health_notice(True, OllamaState(False), MODELS)
        self.assertIn("Ollama is not running", notice.message)
        self.assertEqual(notice.command, "ollama serve")

    def test_missing_model_gives_the_pull_line(self):
        notice = health_notice(True, OllamaState(True, frozenset({"qwen3.5:9b", "phi4-mini"})), MODELS)
        self.assertEqual(notice.command, "ollama pull qwen2.5-coder:7b")

    def test_all_ready_means_no_banner(self):
        everything = frozenset(MODELS.values())
        self.assertIsNone(health_notice(True, OllamaState(True, everything), MODELS))

    def test_chat_failure_picks_the_right_fix(self):
        self.assertEqual(chat_failure_notice(OllamaState(False), MODELS).command, "ollama serve")
        self.assertEqual(chat_failure_notice(OllamaState(True, frozenset(MODELS.values())), MODELS).command, "")


class _Stub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def do_GET(self):
        if self.path == "/api/v1/health":
            body = {"ok": True, "api": "v1", "server": "mahiki"}
        elif self.path == "/api/tags":
            body = {"models": [{"name": "qwen3.5:9b"}, {"name": "phi4-mini:latest"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]  # nothing listens here now


class HttpProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_server_and_ollama_answer(self):
        probe = HttpProbe(self.url, self.url)
        self.assertTrue(probe.server_running())
        state = probe.ollama()
        self.assertTrue(state.running)
        self.assertEqual(state.installed, {"qwen3.5:9b", "phi4-mini:latest"})

    def test_nothing_listening_means_not_running(self):
        dead = f"http://127.0.0.1:{_closed_port()}"
        probe = HttpProbe(dead, dead, timeout=1)
        self.assertFalse(probe.server_running())
        self.assertFalse(probe.ollama().running)

    def test_fake_probe_follows_its_settings(self):
        probe = FakeProbe(server=False, ollama_running=True, installed={"phi4-mini"})
        self.assertFalse(probe.server_running())
        self.assertEqual(probe.ollama().installed, frozenset({"phi4-mini"}))


if __name__ == "__main__":
    unittest.main()
