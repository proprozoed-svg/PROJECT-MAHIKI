"""GET /status: server, Ollama, installed or missing models, and circuit states.

A fake Ollama server answers /api/tags, so no real Ollama or model is needed. Nothing here calls a model.
"""
import http.client
import json
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.models import build_models
from mahiki.service import Service
from mahiki.status import build_status
from tests.support import good_responder
from tests.support import device_headers

CHAT, CODE, SMALL = "qwen3.5:9b", "qwen2.5-coder:7b", "phi4-mini"


class FakeOllama:
    """Serves /api/tags with the models it was given. Counts requests so tests can see the probe."""

    def __init__(self, installed):
        self.installed = list(installed)
        self.tag_calls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path == "/api/tags":
                    outer.tag_calls += 1
                    body = json.dumps({"models": [{"name": n} for n in outer.installed]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def env_for(url, **extra):
    env = {
        "MAHIKI_LOCAL_URL": url,
        "MAHIKI_CHAT_MODEL": CHAT,
        "MAHIKI_CODE_MODEL": CODE,
        "MAHIKI_SMALL_MODEL": SMALL,
    }
    env.update(extra)
    return env


class StatusReport(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOllama([CHAT, CODE])  # phi4-mini is NOT installed on this fake server
        self.models = build_models(env_for(self.fake.url))

    def tearDown(self):
        self.fake.close()

    def by_name(self, status):
        return {m["name"]: m for m in status["models"]}

    def test_reports_server_and_ollama_reachable(self):
        status = build_status(self.models)
        self.assertTrue(status["server"]["up"])
        self.assertTrue(status["ollama"]["reachable"])
        self.assertEqual(status["ollama"]["url"], self.fake.url)

    def test_installed_models_are_marked_and_have_no_pull_command(self):
        models = self.by_name(build_status(self.models))
        self.assertTrue(models[CHAT]["installed"])
        self.assertIsNone(models[CHAT]["pull"])
        self.assertEqual(models[CODE]["roles"], ["coder"])

    def test_missing_model_gets_the_exact_pull_command(self):
        models = self.by_name(build_status(self.models))
        self.assertFalse(models[SMALL]["installed"])
        self.assertEqual(models[SMALL]["pull"], f"ollama pull {SMALL}")
        self.assertEqual(models[SMALL]["roles"], ["coder", "study"])

    def test_tag_suffix_latest_counts_as_installed(self):
        fake = FakeOllama([f"{SMALL}:latest"])
        try:
            models = self.by_name(build_status(build_models(env_for(fake.url))))
            self.assertTrue(models[SMALL]["installed"])
        finally:
            fake.close()

    def test_unreachable_ollama_says_so_and_gives_pull_commands_anyway(self):
        models = build_models(env_for(closed_port_url()))
        status = build_status(models)
        self.assertFalse(status["ollama"]["reachable"])
        for row in status["models"]:
            self.assertIsNone(row["installed"])
            self.assertEqual(row["pull"], f"ollama pull {row['name']}")

    def test_each_route_shows_its_circuit_state(self):
        status = build_status(self.models)
        routes = {(r["role"], r["route"]): r for r in status["routes"]}
        self.assertEqual(routes[("study", "local-main")]["circuit"], "closed")
        self.assertEqual(routes[("study", "local-main")]["model"], CHAT)

    def test_an_open_circuit_is_reported(self):
        breaker = self.models["study"].routes[0][2]
        for _ in range(3):
            breaker.record_failure()
        route = {(r["role"], r["route"]): r for r in build_status(self.models)["routes"]}[("study", "local-main")]
        self.assertEqual(route["circuit"], "open")
        self.assertEqual(route["failures"], 3)

    def test_scripted_model_reports_no_routes_and_no_models(self):
        status = build_status(ScriptedModel(good_responder))
        self.assertEqual(status["routes"], [])
        self.assertEqual(status["models"], [])
        self.assertIsNone(status["ollama"]["reachable"])

    def test_no_keys_appear_in_the_report(self):
        secret = "sk-ant-SECRET-DO-NOT-SHOW-123456"
        models = build_models(env_for(self.fake.url, MAHIKI_ENABLE_CLOUD="1", ANTHROPIC_API_KEY=secret))
        text = json.dumps(build_status(models))
        self.assertNotIn(secret, text)
        self.assertNotIn("ANTHROPIC_API_KEY", text)
        self.assertIn("cloud", text)  # the route is listed, without its key

    def test_probing_does_not_call_a_model(self):
        before = self.fake.tag_calls
        build_status(self.models)
        self.assertEqual(self.fake.tag_calls, before + 1)  # one tags request, nothing else


class StatusRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeOllama([CHAT, CODE])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, build_models(env_for(cls.fake.url)))
        cls.asha = cls.svc.create_user("Asha")
        cls.ben = cls.svc.create_user("Ben")
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.token = cls.svc.login("Asha", cls.asha["key"])["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.fake.close()
        cls.tmp.cleanup()

    def get(self, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = device_headers(self.svc, token=token)
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request("GET", "/api/v1/status", headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_status_needs_a_session(self):
        self.assertEqual(self.get()[0], 401)

    def test_status_answers_with_a_session(self):
        status, data = self.get(self.token)
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["server"]["up"])
        self.assertTrue(body["ollama"]["reachable"])

    def test_status_carries_no_user_data(self):
        _, data = self.get(self.token)
        text = data.decode()
        for private in (self.asha["user"]["id"], self.ben["user"]["id"], "Asha", "Ben", self.asha["key"]):
            self.assertNotIn(private, text)


if __name__ == "__main__":
    unittest.main()
