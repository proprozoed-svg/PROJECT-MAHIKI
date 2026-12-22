"""Intrusion defence: rate limits, probe counts, escalating bans, owner alerts. Defence only."""
import http.client
import contextlib
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki import defence
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.defence import BAN_STEPS_S, PROBE_LIMIT, RATE_LIMIT, Guard
from mahiki.service import Service
from tests.support import device_headers, good_responder

ATTACKER = "203.0.113.7"
ADMIN_KEY = "a-long-admin-key-of-26-chars"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class GuardUnitTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.events = []
        self.guard = Guard(clock=self.clock, on_event=lambda k, f: self.events.append((k, f)), exempt=frozenset())

    def probe(self, n=1, status=404):
        for _ in range(n):
            self.guard.refused(ATTACKER, status)

    def test_probes_up_to_the_limit_do_not_ban(self):
        self.probe(PROBE_LIMIT)
        self.assertEqual(self.guard.banned_for(ATTACKER), 0.0)
        self.assertIsNone(self.guard.admit(ATTACKER))

    def test_one_more_probe_bans_for_the_first_step_and_alerts_once(self):
        self.probe(PROBE_LIMIT + 1)
        self.assertEqual(self.guard.banned_for(ATTACKER), BAN_STEPS_S[0])
        self.assertEqual(self.events[0][0], "banned")
        self.assertEqual(self.events[0][1]["address"], ATTACKER)
        self.assertEqual(self.events[0][1]["strikes"], 1)
        self.assertEqual(len(self.events), 1)
        self.assertIn("temporarily blocked", self.guard.admit(ATTACKER))

    def test_successful_answers_are_not_probes(self):
        self.probe(PROBE_LIMIT * 3, status=200)
        self.assertEqual(self.guard.banned_for(ATTACKER), 0.0)

    def test_repeat_offences_escalate_and_the_ban_expires(self):
        seen = []
        for step, seconds in enumerate(BAN_STEPS_S):
            self.probe(PROBE_LIMIT + 1)
            seen.append(round(self.guard.banned_for(ATTACKER)))
            self.clock.now += seconds + 1  # ban runs out
            self.assertEqual(self.guard.banned_for(ATTACKER), 0.0, step)
        self.assertEqual(seen, list(BAN_STEPS_S))

    def test_strikes_reset_after_a_quiet_day(self):
        self.probe(PROBE_LIMIT + 1)
        self.clock.now += BAN_STEPS_S[0] + 1
        self.clock.now += defence.STRIKE_RESET_S + 1
        self.probe(PROBE_LIMIT + 1)
        self.assertEqual(self.guard.banned_for(ATTACKER), BAN_STEPS_S[0])

    def test_rate_limit_bans_a_flood(self):
        for _ in range(RATE_LIMIT):
            self.assertIsNone(self.guard.admit(ATTACKER))
        self.assertIn("slow down", self.guard.admit(ATTACKER))
        self.assertEqual(self.events[0][1]["reason"], "rate limit")
        self.assertGreater(self.guard.banned_for(ATTACKER), 0)

    def test_rate_window_slides(self):
        for _ in range(RATE_LIMIT):
            self.guard.admit(ATTACKER)
        self.clock.now += defence.RATE_WINDOW_S + 1
        self.assertIsNone(self.guard.admit(ATTACKER))

    def test_unban_lifts_the_ban_but_keeps_strikes(self):
        self.probe(PROBE_LIMIT + 1)
        self.assertTrue(self.guard.unban(ATTACKER))
        self.assertIsNone(self.guard.admit(ATTACKER))
        self.assertFalse(self.guard.unban(ATTACKER))
        self.probe(PROBE_LIMIT + 1)
        self.assertEqual(self.guard.banned_for(ATTACKER), BAN_STEPS_S[1])  # second offence: escalated

    def test_other_addresses_are_not_affected(self):
        self.probe(PROBE_LIMIT + 1)
        self.assertIsNone(self.guard.admit("198.51.100.1"))

    def test_loopback_is_exempt_by_default(self):
        guard = Guard(clock=self.clock)
        for _ in range(PROBE_LIMIT * 2):
            guard.refused("127.0.0.1", 404)
        self.assertEqual(guard.banned_for("127.0.0.1"), 0.0)
        for _ in range(RATE_LIMIT + 5):
            self.assertIsNone(guard.admit("127.0.0.1"))

    def test_a_failing_alert_hook_never_changes_the_answer(self):
        def boom(kind, fields):
            raise RuntimeError("notify down")
        guard = Guard(clock=self.clock, on_event=boom, exempt=frozenset())
        for _ in range(PROBE_LIMIT + 1):
            guard.refused(ATTACKER, 403)
        self.assertGreater(guard.banned_for(ATTACKER), 0)

    def test_memory_stays_bounded(self):
        old = defence.MAX_TRACKED
        defence.MAX_TRACKED = 50
        try:
            for i in range(500):
                self.guard.admit(f"10.0.{i // 250}.{i % 250}")
            self.assertLessEqual(len(self.guard._recs), 50)
        finally:
            defence.MAX_TRACKED = old


KEY = b"k" * 32


class GuardApiTests(unittest.TestCase):
    """The guard wired into the real HTTP server, with loopback made non-exempt so the test can ban it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.alerts = []
        cls.svc.on_alert = cls.alerts.append
        cls.server = make_server(cls.svc, port=0, admin_key=ADMIN_KEY)
        cls.server.guard = Guard(on_event=cls.svc.security_event, exempt=frozenset())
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
        conn.request(method, path, headers=headers or {"X-Requested-With": "mahiki"})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, (json.loads(data) if data else None)

    def test_probe_flood_bans_journals_alerts_and_admin_can_lift_it(self):
        # One ordered sequence: each step depends on the one before it.
        device = device_headers(self.svc)
        status, _ = self.send("GET", "/api/v1/admin/bans",
                              {"X-Admin-Key": "wrong", "X-Requested-With": "mahiki", **device})
        self.assertIn(status, (403, 429))  # a wrong admin key is refused, never served
        statuses = [self.send("GET", "/api/v1/nothing-here")[0] for _ in range(PROBE_LIMIT + 5)]
        self.assertEqual(statuses[0], 404)  # the earlier wrong admin key counted as one probe
        self.assertIn(429, statuses)  # the flood trips the ban partway through
        self.assertEqual(statuses[-1], 429)
        status, body = self.send("GET", "/api/v1/health")
        self.assertEqual(status, 429)
        self.assertIn("temporarily blocked", body["error"])
        status, body = self.send("GET", "/api/v1/admin/bans", {"X-Admin-Key": ADMIN_KEY, **device})
        self.assertEqual(status, 200)  # the correct admin key always gets through a ban
        self.assertEqual(body["bans"][0]["address"], "127.0.0.1")
        self.assertTrue(any(a["kind"] == "banned" and a["address"] == "127.0.0.1" for a in self.alerts))
        journal = open(self.svc.auth_journal.path, encoding="utf-8").read()
        self.assertIn("security_banned", journal)
        self.assertIn("127.0.0.1", journal)
        payload = json.dumps({"address": "127.0.0.1"}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/v1/admin/unban", body=payload, headers={
            "X-Requested-With": "mahiki", "X-Admin-Key": ADMIN_KEY, **device,
            "Content-Type": "application/json", "Content-Length": str(len(payload))})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(resp.read())["unbanned"])
        conn.close()
        status, _ = self.send("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(any(a["kind"] == "unbanned" for a in self.alerts))


    def test_a_registered_device_does_not_get_its_home_network_banned(self):
        device = device_headers(self.svc)
        for _ in range(PROBE_LIMIT + 5):  # an app that keeps asking after its session ended
            self.assertEqual(self.send("GET", "/api/v1/status", device)[0], 401)
        self.assertEqual(self.server.guard.bans(), [])

    def test_a_rotated_admin_key_no_longer_passes_a_ban(self):
        address = "127.0.0.1"
        new_key = self.svc.rotate_admin_key()
        try:
            for _ in range(PROBE_LIMIT + 1):
                self.server.guard.refused(address, 403)
            self.assertEqual(self.send("GET", "/api/v1/health", {"X-Admin-Key": ADMIN_KEY})[0], 429)
            self.assertEqual(self.send("GET", "/api/v1/health", {"X-Admin-Key": new_key})[0], 200)
        finally:
            self.server.guard.unban(address)
            for name in ("admin.json", "admin.rotated"):
                (self.svc._home / name).unlink()

    def test_one_address_cannot_take_every_connection(self):
        with mock.patch("mahiki.api.LOOPBACK", frozenset()), mock.patch("mahiki.api.MAX_CONNECTIONS", 3):
            held = [socket.create_connection(("127.0.0.1", self.port), timeout=5) for _ in range(6)]
            try:
                self.assertEqual(held[0].recv(10), b"")  # the oldest idle ones gave way
                deadline = time.monotonic() + 5  # the last of the six may still be on its way
                while self.server._conns.get("127.0.0.1") != 3 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(self.server._conns["127.0.0.1"], 3)
            finally:
                for sock in held:
                    sock.close()

    def test_a_flood_of_hang_ups_leaves_the_console_quiet(self):
        with mock.patch("mahiki.api.LOOPBACK", frozenset()), mock.patch("mahiki.api.MAX_CONNECTIONS", 3), \
                contextlib.redirect_stderr(io.StringIO()) as console:
            for _ in range(30):  # each one gives way to a later one with half a request sent
                sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                self.addCleanup(sock.close)
                sock.sendall(b"GET /api/v1/health HTTP/1.1\r\n")
            time.sleep(0.3)
        self.assertEqual(console.getvalue(), "")

    def test_a_mapped_address_is_its_own_visitor(self):
        self.assertEqual(Guard.key_for("::ffff:203.0.113.7"), "203.0.113.7")
        self.assertNotEqual(Guard.key_for("::ffff:203.0.113.7"), Guard.key_for("::ffff:203.0.113.8"))


class JournalIntegrityTests(unittest.TestCase):
    """Red team L01 to L04 on the auth journal: re-chaining, deletion, tail cuts and removed heads."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "auth.jsonl"
        from mahiki.journal import Journal
        self.journal = Journal(self.path, KEY)
        for i in range(10):
            self.journal.append("server", "security_banned", address=f"203.0.113.{i}")

    def tearDown(self):
        self.tmp.cleanup()

    def test_intact_journal_verifies(self):
        from mahiki.journal import verify
        self.assertTrue(verify(self.path, KEY)[0])

    def test_re_chained_edit_is_detected(self):
        import hashlib
        from mahiki.journal import head_path, verify
        prev, out = "0" * 64, []
        for line in self.path.read_text().splitlines():
            rec = json.loads(line)
            rec["address"], rec["prev"] = "198.51.100.1", prev
            line = json.dumps(rec, sort_keys=True)
            prev = hashlib.sha256(line.encode()).hexdigest()
            out.append(line)
        self.path.write_text("\n".join(out) + "\n")
        head_path(self.path).write_text(json.dumps({"seq": len(out), "hash": prev, "mac": "forged"}))
        self.assertFalse(verify(self.path, KEY)[0])

    def test_deleted_log_is_detected(self):
        from mahiki.journal import verify
        self.path.unlink()
        self.assertFalse(verify(self.path, KEY)[0])

    def test_cut_tail_and_removed_head_are_detected(self):
        from mahiki.journal import head_path, verify
        self.path.write_text("\n".join(self.path.read_text().splitlines()[:3]) + "\n")
        self.assertFalse(verify(self.path, KEY)[0])
        head_path(self.path).unlink()
        self.assertFalse(verify(self.path, KEY)[0])

    def test_new_lines_on_a_tampered_log_do_not_hide_it(self):
        from mahiki.journal import verify
        from mahiki.journal import JournalError
        self.path.write_text("\n".join(self.path.read_text().splitlines()[:7]) + "\n")
        with self.assertRaises(JournalError):  # the writer refuses to extend a cut journal
            self.journal.append("server", "login_ok")
        self.assertFalse(verify(self.path, KEY)[0])


if __name__ == "__main__":
    unittest.main()
