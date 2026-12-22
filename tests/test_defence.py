"""Intrusion defence: rate limits, probe counts, escalating bans, owner alerts. Defence only."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki import defence
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.defence import BAN_STEPS_S, PROBE_LIMIT, RATE_LIMIT, Guard
from mahiki.service import Service
from tests.support import good_responder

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
        status, _ = self.send("GET", "/api/v1/admin/bans", {"X-Admin-Key": "wrong", "X-Requested-With": "mahiki"})
        self.assertIn(status, (403, 429))  # a wrong admin key is refused, never served
        statuses = [self.send("GET", "/api/v1/nothing-here")[0] for _ in range(PROBE_LIMIT + 5)]
        self.assertEqual(statuses[0], 404)  # the earlier wrong admin key counted as one probe
        self.assertIn(429, statuses)  # the flood trips the ban partway through
        self.assertEqual(statuses[-1], 429)
        status, body = self.send("GET", "/api/v1/health")
        self.assertEqual(status, 429)
        self.assertIn("temporarily blocked", body["error"])
        status, body = self.send("GET", "/api/v1/admin/bans", {"X-Admin-Key": ADMIN_KEY})
        self.assertEqual(status, 200)  # the correct admin key always gets through a ban
        self.assertEqual(body["bans"][0]["address"], "127.0.0.1")
        self.assertTrue(any(a["kind"] == "banned" and a["address"] == "127.0.0.1" for a in self.alerts))
        journal = open(self.svc.auth_journal.path, encoding="utf-8").read()
        self.assertIn("security_banned", journal)
        self.assertIn("127.0.0.1", journal)
        payload = json.dumps({"address": "127.0.0.1"}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/v1/admin/unban", body=payload, headers={
            "X-Requested-With": "mahiki", "X-Admin-Key": ADMIN_KEY,
            "Content-Type": "application/json", "Content-Length": str(len(payload))})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(resp.read())["unbanned"])
        conn.close()
        status, _ = self.send("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(any(a["kind"] == "unbanned" for a in self.alerts))


if __name__ == "__main__":
    unittest.main()


class JournalIntegrityTests(unittest.TestCase):
    """Red team L01 to L04 on the auth journal: re-chaining, deletion, tail cuts and removed heads."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "auth.jsonl"
        from mahiki.journal import Journal
        self.journal = Journal(self.path)
        for i in range(10):
            self.journal.append("server", "security_banned", address=f"203.0.113.{i}")

    def tearDown(self):
        self.tmp.cleanup()

    def test_intact_journal_verifies(self):
        from mahiki.journal import verify
        self.assertTrue(verify(self.path)[0])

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
        self.assertFalse(verify(self.path)[0])

    def test_deleted_log_is_detected(self):
        from mahiki.journal import verify
        self.path.unlink()
        self.assertFalse(verify(self.path)[0])

    def test_cut_tail_and_removed_head_are_detected(self):
        from mahiki.journal import head_path, verify
        self.path.write_text("\n".join(self.path.read_text().splitlines()[:3]) + "\n")
        self.assertFalse(verify(self.path)[0])
        head_path(self.path).unlink()
        self.assertFalse(verify(self.path)[0])

    def test_new_lines_on_a_tampered_log_do_not_hide_it(self):
        from mahiki.journal import verify
        from mahiki.journal import JournalBroken
        self.path.write_text("\n".join(self.path.read_text().splitlines()[:7]) + "\n")
        with self.assertRaises(JournalBroken):  # the writer refuses to extend a cut journal
            self.journal.append("server", "login_ok")
        self.assertFalse(verify(self.path)[0])


class UpgradeTests(unittest.TestCase):
    """Folders written by older versions must still log in, and keep verifying."""

    def test_plain_head_with_no_key_is_accepted_and_then_signed(self):
        import hashlib
        from mahiki.journal import Journal, head_path, key_path, verify
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "auth.jsonl"
            Journal(path).append("server", "login_ok")
            key_path(path).unlink()  # an older version kept no key at all
            head = json.loads(head_path(path).read_text())
            head_path(path).write_text(json.dumps({"seq": head["seq"], "hash": head["hash"]}))  # plain head
            self.assertTrue(verify(path)[0])
            Journal(path).append("server", "login_ok")  # must not raise: upgraded in place
            self.assertTrue(verify(path)[0])
            self.assertIn("mac", json.loads(head_path(path).read_text()))

    def test_key_beside_the_log_is_moved_out_and_still_works(self):
        from mahiki.journal import Journal, key_path, verify
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "auth.jsonl"
            Journal(path).append("server", "login_ok")
            legacy = Path(str(path) + ".key")
            legacy.write_bytes(key_path(path).read_bytes())  # an older version's key beside the log
            key_path(path).unlink()
            Journal(path).append("server", "login_ok")
            self.assertFalse(legacy.exists())  # moved out of the data folder
            self.assertTrue(verify(path)[0])

    def test_key_is_kept_outside_the_data_folder(self):
        from mahiki.journal import Journal, key_path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "auth.jsonl"
            Journal(path).append("server", "login_ok")
            self.assertFalse(Path(str(path) + ".key").exists())
            self.assertFalse(str(key_path(path)).startswith(d))


class QuarantineTests(unittest.TestCase):
    """A real tamper event blocks writes (fail closed). The owner, with the admin key, can set the damaged log aside."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.alerts = []
        self.svc.on_alert = self.alerts.append

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_tamper_blocks_then_quarantine_starts_a_fresh_signed_log(self):
        from mahiki.journal import JournalBroken, verify
        self.svc.auth_journal.append("server", "login_ok")
        self.svc.auth_journal.append("server", "login_ok")
        path = self.svc.auth_journal.path
        path.write_text("\n".join(path.read_text().splitlines()[:1]) + "\n")  # cut the tail
        with self.assertRaises(JournalBroken):
            self.svc.auth_journal.append("server", "login_ok")  # fail closed
        result = self.svc.quarantine_auth_log()
        self.assertTrue(any(name.startswith("auth.jsonl.quarantined-") for name in result["quarantined"]))
        self.assertTrue(verify(path)[0])  # the fresh log is intact
        self.svc.auth_journal.append("server", "login_ok")  # and it accepts writes again
        self.assertTrue(verify(path)[0])
        text = path.read_text()
        self.assertIn("log_quarantined", text)
        self.assertTrue(any(a["kind"] == "log_quarantined" for a in self.alerts))

    def test_quarantine_route_needs_the_admin_key(self):
        from mahiki.api import make_server
        import threading, http.client
        server = make_server(self.svc, port=0, admin_key=ADMIN_KEY)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/v1/admin/quarantine-auth-log", body=b"", headers={"X-Requested-With": "mahiki"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()


class QuarantineRoundTwoTests(unittest.TestCase):
    def test_two_quarantines_never_overwrite_each_other(self):
        from mahiki.service import Service
        from mahiki.adapters import ScriptedModel
        from tests.support import good_responder
        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(good_responder))
            try:
                for _ in range(2):
                    svc.auth_journal.append("server", "login_ok")
                    svc.auth_journal.append("server", "login_ok")  # two lines, so the cut below removes real data
                    p = svc.auth_journal.path
                    p.write_text("\n".join(p.read_text().splitlines()[:1]) + "\n")
                    svc.quarantine_auth_log()
                copies = sorted(x.name for x in Path(d).glob("*quarantined-*"))
                self.assertEqual(len(copies), 4)  # log and head, twice: no copy replaced another
            finally:
                svc.close()

    def test_a_paused_sign_in_answers_503_not_500(self):
        from mahiki.service import Service, ApiError
        from mahiki.adapters import ScriptedModel
        from tests.support import good_responder
        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(good_responder))
            try:
                made = svc.create_user("Ana")
                svc.auth_journal.append("server", "login_ok")
                p = svc.auth_journal.path
                p.write_text("", encoding="utf-8")  # the log is gone but its head and key remain
                with self.assertRaises(ApiError) as ctx:
                    svc.login("Ana", made["key"], "local")
                self.assertEqual(ctx.exception.status, 503)
            finally:
                svc.close()
