"""`mahiki init`: first run, re-run, and Ollama checks. Uses a fake Ollama on localhost and temp folders."""
import io
import json
import socket
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from mahiki.init_cmd import check_ollama, run_init, wanted_models
from mahiki.service import Service


class FakeOllama:
    """Serves GET /api/tags with the given model names. Nothing else."""

    def __init__(self, models):
        names = list(models)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/tags":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps({"models": [{"name": n} for n in names]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def closed_port_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"  # nothing listens here now


class InitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.service = Service(self.home, models={})

    def tearDown(self):
        self.service.close()
        self.tmp.cleanup()

    def run_cmd(self, env, name=None, input_fn=None):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run_init(self.service, self.home, env, name=name,
                            input_fn=input_fn or (lambda prompt: (_ for _ in ()).throw(EOFError())))
        return code, buf.getvalue()

    def test_first_run_creates_one_user_and_shows_key_once(self):
        with FakeOllama(["qwen3.5:9b", "qwen2.5-coder:7b", "phi4-mini:latest"]) as fake:
            code, out = self.run_cmd({"MAHIKI_LOCAL_URL": fake.url}, name="Asha")
        self.assertEqual(code, 0)
        self.assertEqual(self.service.users.count(), 1)
        key_lines = [line for line in out.splitlines() if line.startswith("k_")]
        self.assertEqual(len(key_lines), 1, out)
        self.assertIn("all models are installed", out)
        self.assertNotIn("ollama pull", out)

    def test_key_is_not_written_to_any_file(self):
        with FakeOllama([]) as fake:
            _, out = self.run_cmd({"MAHIKI_LOCAL_URL": fake.url}, name="Asha")
        key = next(line for line in out.splitlines() if line.startswith("k_"))
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn(key.encode(), path.read_bytes(), f"key found in {path.name}")

    def test_rerun_creates_nothing_and_does_not_print_a_key(self):
        with FakeOllama([]) as fake:
            self.run_cmd({"MAHIKI_LOCAL_URL": fake.url}, name="Asha")
            before = (self.service.users.count(), sorted(p.name for p in self.home.iterdir()))
            code, out = self.run_cmd({"MAHIKI_LOCAL_URL": fake.url}, name="Someone Else")
        self.assertEqual(code, 0)
        self.assertEqual(self.service.users.count(), before[0])
        self.assertIn("Nothing was created or changed", out)
        self.assertFalse([l for l in out.splitlines() if l.startswith("k_")])
        self.assertNotIn("Someone Else", out.split("Next steps")[0].replace("Already set up", ""))

    def test_missing_models_get_exact_pull_lines(self):
        with FakeOllama(["qwen3.5:9b"]) as fake:
            _, out = self.run_cmd({"MAHIKI_LOCAL_URL": fake.url}, name="Asha")
        self.assertIn("  ollama pull qwen2.5-coder:7b", out)
        self.assertIn("  ollama pull phi4-mini", out)
        self.assertNotIn("  ollama pull qwen3.5:9b", out)

    def test_ollama_not_running_is_said_plainly(self):
        code, out = self.run_cmd({"MAHIKI_LOCAL_URL": closed_port_url()}, name="Asha")
        self.assertEqual(code, 0)
        self.assertIn("Ollama is not running", out)
        self.assertIn("ollama serve", out)
        self.assertEqual(self.service.users.count(), 1)

    def test_name_is_asked_when_missing_and_refused_without_input(self):
        code, out = self.run_cmd({"MAHIKI_LOCAL_URL": closed_port_url()})
        self.assertEqual(code, 2)
        self.assertIn('mahiki init --name', out)
        self.assertEqual(self.service.users.count(), 0)

    def test_name_from_prompt(self):
        code, _ = self.run_cmd({"MAHIKI_LOCAL_URL": closed_port_url()}, input_fn=lambda p: "  Ravi  ")
        self.assertEqual(code, 0)
        self.assertEqual(self.service.users.count(), 1)

    def test_check_ollama_reads_tags_and_adds_latest(self):
        with FakeOllama(["phi4-mini"]) as fake:
            running, installed = check_ollama(fake.url)
        self.assertTrue(running)
        self.assertEqual(installed, {"phi4-mini:latest"})

    def test_wanted_models_uses_env_overrides(self):
        self.assertEqual(
            wanted_models({"MAHIKI_CHAT_MODEL": "x:1b"}),
            ["x:1b", "qwen2.5-coder:7b", "phi4-mini"],
        )


if __name__ == "__main__":
    unittest.main()
