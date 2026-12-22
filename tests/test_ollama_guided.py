"""doctor --check-ollama (loopback only, 3 s, fakes) and init --guided (plain questions, --dry-run)."""
import http.server
import io
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki import doctor
from mahiki.__main__ import main
from mahiki.adapters import ScriptedModel
from mahiki.admin_key import read_admin_key_file
from mahiki.guided import run_guided
from mahiki.init_cmd import check_ollama
from mahiki.service import Service
from tests.support import good_responder

POSIX = os.name != "nt"


def find(checks, name):
    return [c for c in checks if c.name == name][0]


class OllamaCheck(unittest.TestCase):
    def test_a_network_address_is_refused_without_asking_it(self):
        check = mock.Mock(return_value=(True, set()))
        c = doctor.ollama_checks({"MAHIKI_LOCAL_URL": "http://192.168.1.9:11434"}, check)
        self.assertEqual(c[0].status, doctor.FAIL)
        check.assert_not_called()

    def test_no_answer_warns_with_the_start_fix(self):
        c = doctor.ollama_checks({}, lambda base, timeout: (False, set()))
        self.assertEqual(c[0].status, doctor.WARN)
        self.assertIn("ollama serve", c[0].fix)

    def test_pulled_models_pass_and_missing_ones_get_the_exact_pull_line(self):
        installed = {"qwen3.5:9b", "phi4-mini:latest"}  # phi4-mini is listed untagged by Ollama
        c = doctor.ollama_checks({}, lambda base, timeout: (True, installed))
        self.assertEqual(find(c, "Ollama").status, doctor.PASS)
        self.assertEqual(find(c, "model qwen3.5:9b").status, doctor.PASS)
        self.assertEqual(find(c, "model phi4-mini").status, doctor.PASS)
        missing = find(c, "model qwen2.5-coder:7b")
        self.assertEqual(missing.status, doctor.WARN)
        self.assertEqual(missing.fix, "ollama pull qwen2.5-coder:7b")

    def test_the_request_uses_a_three_second_timeout(self):
        check = mock.Mock(return_value=(False, set()))
        doctor.ollama_checks({}, check)
        self.assertEqual(check.call_args.kwargs["timeout"], 3.0)

    def test_without_the_flag_nothing_is_asked(self):
        with mock.patch("mahiki.init_cmd.check_ollama") as ask:
            checks = doctor.run_checks(Path(tempfile.mkdtemp()), {})
        ask.assert_not_called()
        self.assertEqual(find(checks, "Ollama").status, doctor.PASS)

    def test_a_fake_ollama_on_loopback_answers_through_the_real_probe(self):
        class Fake(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"models": [{"name": "qwen3.5:9b"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}"
            c = doctor.ollama_checks({"MAHIKI_LOCAL_URL": url})
            self.assertEqual(find(c, "model qwen3.5:9b").status, doctor.PASS)
            self.assertEqual(find(c, "model phi4-mini").status, doctor.WARN)
        finally:
            server.shutdown()
            server.server_close()

    def test_a_server_that_never_answers_gives_up_after_about_three_seconds(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)  # accepts the connection, never answers
        try:
            url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            started = time.monotonic()
            running, _ = check_ollama(url, timeout=3.0)
            elapsed = time.monotonic() - started
        finally:
            listener.close()
        self.assertFalse(running)
        self.assertLess(elapsed, 6.0)


class Guided(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, home, answers, dry_run=False, name=None):
        seq = iter(answers)
        out = io.StringIO()
        factory = lambda h: Service(h, ScriptedModel(good_responder))  # noqa: E731
        with redirect_stdout(out):
            code = run_guided(home, {}, dry_run=dry_run, name=name, service_factory=factory,
                              ask=lambda prompt: next(seq), out=lambda s: print(s))
        return code, out.getvalue()

    def test_a_dry_run_asks_the_same_questions_and_changes_nothing(self):
        home = self.base / "data"
        code, text = self.run_it(home, ["", "y", "", "Gia", "1"], dry_run=True)
        self.assertEqual(code, 0)
        self.assertFalse(home.exists())
        self.assertIn("Would create the data folder", text)
        self.assertIn("Would create the first user Gia", text)
        self.assertIn("Dry run: nothing was changed", text)
        self.assertNotIn("adm_", text)
        self.assertNotIn("k_", text)

    def test_a_full_run_creates_the_folder_key_file_and_first_user(self):
        home = self.base / "data"
        key_path = home / "admin.key"
        code, text = self.run_it(home, [str(home), "y", "", "Gia", "1"])
        self.assertEqual(code, 0)
        self.assertTrue(key_path.is_file())
        if POSIX:
            self.assertEqual(oct(key_path.stat().st_mode & 0o777), "0o600")
        key = read_admin_key_file(key_path)  # the file meets the server's rules
        self.assertIn(key, text)  # shown once, here
        self.assertIn(f"MAHIKI_ADMIN_KEY_FILE={key_path}", text)
        db = sqlite3.connect(str(home / "users.db"))
        try:
            self.assertEqual([r[0] for r in db.execute("SELECT name FROM users")], ["Gia"])
        finally:
            db.close()

    def test_an_existing_key_file_is_never_overwritten(self):
        home = self.base / "data"
        home.mkdir()
        existing = home / "admin.key"
        existing.write_text("adm_existing_key_that_must_survive_1234\n", encoding="utf-8")
        code, text = self.run_it(home, ["", "y", "", "", "1"], name="Gia")
        self.assertIn("already exists", text)
        self.assertEqual(existing.read_text(encoding="utf-8"), "adm_existing_key_that_must_survive_1234\n")

    def test_an_existing_user_means_no_new_user_is_created(self):
        home = self.base / "data"
        self.run_it(home, ["", "n", "Gia", "1"])
        code, text = self.run_it(home, ["", "n", "1"], name="Hal")
        self.assertEqual(code, 0)
        self.assertIn("already exist", text)
        db = sqlite3.connect(str(home / "users.db"))
        try:
            self.assertEqual([r[0] for r in db.execute("SELECT name FROM users")], ["Gia"])
        finally:
            db.close()

    def test_a_blank_name_creates_nobody_and_says_how_to_add_one(self):
        code, text = self.run_it(self.base / "data", ["", "n", "", "1"])
        self.assertEqual(code, 0)
        self.assertIn("no user was created", text)

    def test_tls_option_two_with_missing_files_stops_and_says_so(self):
        code, text = self.run_it(self.base / "data", ["", "n", "Gia", "2", "/no/cert.pem", "/no/key.pem"])
        self.assertEqual(code, 1)
        self.assertIn("not found", text)

    def test_tls_option_two_with_real_files_prints_the_serve_line_with_them(self):
        cert, key = self.base / "c.pem", self.base / "k.pem"
        cert.write_text("x", encoding="utf-8")
        key.write_text("x", encoding="utf-8")
        code, text = self.run_it(self.base / "data", ["", "n", "Gia", "2", str(cert), str(key)])
        self.assertEqual(code, 0)
        self.assertIn(f"--tls-cert {cert}", text)

    def test_dry_run_needs_guided_on_the_command_line(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.base / "x")}), redirect_stdout(out):
            code = main(["init", "--dry-run"])
        self.assertEqual(code, 2)
        self.assertFalse((self.base / "x").exists())


if __name__ == "__main__":
    unittest.main()
