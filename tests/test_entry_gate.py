"""Entry passphrase: strength rules, never echoed, required on every route except health and index."""
import http.client
import json
import tempfile
import threading
import unittest

from mahiki import entry_gate
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.service import Service
from tests.support import device_headers, good_responder

STRONG = "Test-Gate-2026-Strong!"  # a test value only, never a real one


class StrengthTests(unittest.TestCase):
    def test_strong_value_passes(self):
        entry_gate.check_strength(STRONG)

    def test_short_or_simple_values_are_refused_and_never_echoed(self):
        for weak in ("short1A!", "alllowercaseonlyvalue", "aaaaaaaaaaaaaaaaaaaaaa", "ABCDEFGHIJKLMNOPQ"):
            with self.assertRaises(entry_gate.WeakPassphrase) as ctx:
                entry_gate.check_strength(weak)
            self.assertNotIn(weak, str(ctx.exception))

    def test_unset_means_off(self):
        self.assertIsNone(entry_gate.load({}))
        self.assertIsNone(entry_gate.load({entry_gate.ENV_NAME: ""}))

    def test_env_value_is_loaded_when_strong(self):
        self.assertEqual(entry_gate.load({entry_gate.ENV_NAME: STRONG}), STRONG)

    def test_weak_env_value_refuses_and_the_message_hides_it(self):
        with self.assertRaises(entry_gate.WeakPassphrase) as ctx:
            entry_gate.load({entry_gate.ENV_NAME: "password"})
        self.assertNotIn("password", str(ctx.exception))


class GateApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.server = make_server(cls.svc, port=0, entry_passphrase=STRONG)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def send(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, headers={"X-Requested-With": "mahiki", **(headers or {})})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, (json.loads(data) if data else None)

    def test_health_is_open_and_other_routes_need_the_passphrase(self):
        self.assertEqual(self.send("GET", "/api/v1/health")[0], 200)
        status, body = self.send("POST", "/api/v1/login", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "entry passphrase needed")

    def test_wrong_passphrase_is_refused_without_echo(self):
        status, body = self.send("GET", "/api/v1/status", {"X-Entry-Passphrase": "guess"})
        self.assertEqual(status, 401)
        self.assertNotIn("guess", json.dumps(body))

    def test_right_passphrase_gets_past_the_gate(self):
        self.assertEqual(self.send("GET", "/api/v1/status", {"X-Entry-Passphrase": STRONG})[1]["error"],
                         "this device is not registered")  # the gate comes on top of the device key, not instead of it
        device = device_headers(self.svc)
        status, _ = self.send("GET", "/api/v1/status", {"X-Entry-Passphrase": STRONG, **device})
        self.assertEqual(status, 401)  # past the gate, now needs a user token: "log in first"
        status, body = self.send("GET", "/api/v1/status", {"X-Entry-Passphrase": STRONG, **device})
        self.assertEqual(body.get("error"), "log in first")

    def test_the_value_is_never_written_to_the_journal(self):
        self.send("GET", "/api/v1/status", {"X-Entry-Passphrase": "guess"})
        import pathlib
        for path in pathlib.Path(self.tmp.name).rglob("*"):
            if path.is_file():
                self.assertNotIn(STRONG, path.read_bytes().decode("utf-8", errors="ignore"), path.name)

    def test_weak_value_refuses_to_build_a_server(self):
        with self.assertRaises(entry_gate.WeakPassphrase):
            make_server(self.svc, port=0, entry_passphrase="weak")


if __name__ == "__main__":
    unittest.main()


class StrengthRoundTwoTests(unittest.TestCase):
    """Weak shapes from the red-team round: general rules, not a list of values."""

    def test_common_shapes_are_refused(self):
        for weak in ("Password12345678", "Mahiki2026Mahiki", "Aa1Aa1Aa1Aa1Aa1Aa1",
                     "Qwertyuiop123456", "Abcdefgh12345678", "Tr0ub4dor&Tr0ub4dor"):
            with self.assertRaises(entry_gate.WeakPassphrase, msg=weak) as ctx:
                entry_gate.check_strength(weak)
            self.assertNotIn(weak, str(ctx.exception))

    def test_non_ascii_is_refused_at_start(self):
        with self.assertRaises(entry_gate.WeakPassphrase):
            entry_gate.check_strength("परिवार-Gate-2026-strong!")

    def test_a_long_random_mixed_value_passes(self):
        entry_gate.check_strength("v7#Lq2!mZp9@Ksr4&Tb1")


class EntryLimiterTests(unittest.TestCase):
    def test_twenty_wrong_guesses_lock_that_address_and_alert_once(self):
        now = [0.0]
        limiter = entry_gate.EntryLimiter(clock=lambda: now[0])
        events = []
        for _ in range(entry_gate.EntryLimiter.PER_ADDRESS):
            events += limiter.failed("203.0.113.9")
        self.assertTrue(limiter.locked("203.0.113.9"))
        self.assertEqual([e[0] for e in events], ["entry_locked"])
        self.assertFalse(limiter.locked("198.51.100.1"))
        now[0] += entry_gate.EntryLimiter.LOCK_S + 1
        self.assertFalse(limiter.locked("203.0.113.9"))

    def test_global_spike_is_raised_once(self):
        limiter = entry_gate.EntryLimiter(clock=lambda: 0.0)
        spikes = []
        for i in range(entry_gate.EntryLimiter.GLOBAL + 5):
            spikes += [e for e in limiter.failed(f"10.1.{i // 250}.{i % 250}") if e[0] == "entry_spike"]
        self.assertEqual(len(spikes), 1)
