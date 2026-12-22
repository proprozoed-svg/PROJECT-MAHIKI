"""Local adapter, circuit breaker, routing and build_model. A fake OpenAI-style server stands in for Ollama."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mahiki.adapters import LocalOpenAIAdapter, ModelError
from mahiki.models import build_models
from mahiki.resilience import CircuitBreaker, RoutedModel


class FakeLocalServer:
    """Answers /v1/models and /v1/chat/completions. Set .fail to return 500."""

    def __init__(self):
        self.fail = False
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200 if not outer.fail else 500)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data": []}')

            def do_POST(self):
                outer.requests += 1
                length = int(self.headers.get("content-length", 0))
                body = json.loads(self.rfile.read(length))
                if outer.fail:
                    self.send_response(500)
                    self.end_headers()
                    return
                reply = {"choices": [{"message": {"role": "assistant", "content": f"local:{body['model']}"}}]}
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(reply).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Flaky:
    """A route that fails on demand and counts calls."""

    def __init__(self, name, fail=True):
        self.name = name
        self.fail = fail
        self.calls = 0

    def complete(self, system, user, max_tokens):
        self.calls += 1
        if self.fail:
            raise ModelError(f"{self.name} down")
        return f"{self.name}-ok"


class LocalAdapterTests(unittest.TestCase):
    def setUp(self):
        self.srv = FakeLocalServer()

    def tearDown(self):
        self.srv.close()

    def test_complete_talks_to_openai_style_endpoint(self):
        adapter = LocalOpenAIAdapter(base_url=self.srv.url, model="qwen-test")
        self.assertEqual(adapter.complete("sys", "hi", 50), "local:qwen-test")

    def test_health_true_on_live_server_false_on_dead_port(self):
        self.assertTrue(LocalOpenAIAdapter(base_url=self.srv.url).healthy())
        self.assertFalse(LocalOpenAIAdapter(base_url="http://127.0.0.1:1").healthy())

    def test_dead_server_raises_model_error_without_crashing(self):
        adapter = LocalOpenAIAdapter(base_url="http://127.0.0.1:1", timeout=1)
        with self.assertRaises(ModelError):
            adapter.complete("sys", "hi", 10)

    def test_server_error_raises_model_error(self):
        self.srv.fail = True
        with self.assertRaises(ModelError):
            LocalOpenAIAdapter(base_url=self.srv.url).complete("s", "u", 10)


class BreakerTests(unittest.TestCase):
    def test_opens_after_threshold_and_half_opens_after_cooldown(self):
        clock = FakeClock()
        b = CircuitBreaker("local", failure_threshold=3, reset_after_s=30, clock=clock)
        for _ in range(3):
            self.assertTrue(b.allow())
            b.record_failure()
        self.assertEqual(b.state, "open")
        self.assertFalse(b.allow())
        clock.now = 31
        self.assertTrue(b.allow())
        self.assertEqual(b.state, "half_open")
        b.record_success()
        self.assertEqual(b.state, "closed")

    def test_failed_trial_reopens(self):
        clock = FakeClock()
        b = CircuitBreaker("local", failure_threshold=1, reset_after_s=10, clock=clock)
        b.record_failure()
        clock.now = 11
        b.allow()
        b.record_failure()
        self.assertEqual(b.state, "open")


class RoutingTests(unittest.TestCase):
    def test_falls_back_to_next_route(self):
        local, cloud = Flaky("local"), Flaky("cloud", fail=False)
        m = RoutedModel([("local", local), ("cloud", cloud)], clock=FakeClock())
        self.assertEqual(m.complete("s", "u", 10), "cloud-ok")
        self.assertEqual(m.last_route, "cloud")

    def test_open_route_is_skipped_fast(self):
        clock = FakeClock()
        local, cloud = Flaky("local"), Flaky("cloud", fail=False)
        m = RoutedModel([("local", local), ("cloud", cloud)], failure_threshold=2, clock=clock, health_ttl_s=0)
        for _ in range(2):
            m.complete("s", "u", 10)
        self.assertEqual(m.route_states()["local"], "open")
        calls_before = local.calls
        m.complete("s", "u", 10)
        self.assertEqual(local.calls, calls_before, "open route must not be called")

    def test_one_route_failing_does_not_block_another(self):
        local, cloud = Flaky("local"), Flaky("cloud", fail=False)
        m = RoutedModel([("local", local), ("cloud", cloud)], failure_threshold=1, clock=FakeClock(), health_ttl_s=0)
        m.complete("s", "u", 10)
        self.assertEqual(m.route_states(), {"local": "open", "cloud": "closed"})
        self.assertEqual(m.complete("s", "u", 10), "cloud-ok")

    def test_all_routes_down_raises(self):
        m = RoutedModel([("local", Flaky("local")), ("cloud", Flaky("cloud"))], clock=FakeClock())
        with self.assertRaises(ModelError):
            m.complete("s", "u", 10)

    def test_unhealthy_route_is_skipped_and_health_is_cached(self):
        class Sick(Flaky):
            checks = 0

            def healthy(self):
                Sick.checks += 1
                return False

        clock = FakeClock()
        sick, good = Sick("local", fail=False), Flaky("cloud", fail=False)
        m = RoutedModel([("local", sick), ("cloud", good)], clock=clock, health_ttl_s=10)
        m.complete("s", "u", 10)
        m.complete("s", "u", 10)
        self.assertEqual(sick.calls, 0)
        self.assertEqual(Sick.checks, 1, "health result is cached within the TTL")


class BuildModelTests(unittest.TestCase):
    def test_cloud_is_off_by_default_even_with_a_key(self):
        models = build_models({"ANTHROPIC_API_KEY": "sk-test"})
        for role in ("study", "coder"):
            self.assertEqual([n for n, _, _ in models[role].routes], ["local-main", "local-small"])

    def test_cloud_only_when_explicitly_enabled(self):
        models = build_models({"ANTHROPIC_API_KEY": "sk-test", "MAHIKI_ENABLE_CLOUD": "1"})
        self.assertEqual([n for n, _, _ in models["coder"].routes], ["local-main", "local-small", "cloud"])

    def test_role_defaults_are_the_researched_models(self):
        models = build_models({})
        self.assertEqual(models["study"].routes[0][1].model, "qwen3.5:9b")
        self.assertEqual(models["coder"].routes[0][1].model, "qwen2.5-coder:7b")
        self.assertEqual(models["coder"].routes[1][1].model, "phi4-mini")
        self.assertEqual(models["study"].routes[0][1].base_url, "http://localhost:11434")

    def test_env_vars_override_defaults(self):
        models = build_models({"MAHIKI_CODE_MODEL": "my-coder", "MAHIKI_SMALL_MODEL": "tiny"})
        self.assertEqual(models["coder"].routes[0][1].model, "my-coder")
        self.assertEqual(models["coder"].routes[1][1].model, "tiny")


if __name__ == "__main__":
    unittest.main()
