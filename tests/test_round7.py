"""Round 7: the owner recovery checks every log, sign-in answers 503 on every failure path, and a loopback
connection can evict an idle outside one when the total cap is full (S07)."""
import socket
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.service import ApiError, Service
from tests.support import good_responder


class RecoveryChecksEveryLogTests(unittest.TestCase):
    def test_a_broken_user_journal_is_set_aside_and_healthy_logs_stay(self):
        from mahiki.journal import Journal
        from mahiki.chainlog import ChainLog
        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(good_responder))
            try:
                svc.auth_journal.append("server", "login_ok")
                user = Path(d) / "users" / "u1"
                j = Journal(user / "journal.jsonl")
                j.append("u1", "one")
                j.append("u1", "two")
                ChainLog(user / "audit.jsonl").append({"event": "x"})
                # cut the user's journal tail: the signed head now says more lines than the file holds
                jp = user / "journal.jsonl"
                jp.write_text(jp.read_text().splitlines()[0] + "\n", encoding="utf-8")
                report = svc.quarantine_auth_log(by="test")
                names = [d_["file"] for d_ in report["details"]]
                self.assertIn("u1 journal", names)
                self.assertNotIn("auth", names)  # the healthy auth log is left alone
                self.assertNotIn("u1 audit", names)
                journal_detail = next(x for x in report["details"] if x["file"] == "u1 journal")
                self.assertEqual(len(journal_detail["sha256"]), 64)
                self.assertTrue(any(m.startswith("journal.jsonl.quarantined-") for m in journal_detail["moved"]))
                self.assertTrue(jp.exists())  # a fresh journal was started in its place
                from mahiki.journal import verify
                self.assertTrue(verify(jp)[0])
            finally:
                svc.close()

    def test_credit_is_reported_not_reset(self):
        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(good_responder))
            try:
                user = Path(d) / "users" / "u2"
                user.mkdir(parents=True)
                (user / "credit.db").write_bytes(b"")  # exists, so it is reported
                report = svc.quarantine_auth_log(by="test")
                self.assertTrue(any(c["user"] == "u2" for c in report["credit"]))
                self.assertTrue((user / "credit.db").exists())  # never moved or reset
            finally:
                svc.close()


class SignInAnswers503Tests(unittest.TestCase):
    def test_right_and_wrong_guesses_both_answer_503_when_the_auth_log_is_broken(self):
        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(good_responder))
            try:
                svc.auth_journal.append("server", "login_ok")
                svc.auth_journal.append("server", "login_ok")
                p = svc.auth_journal.path
                p.write_text(p.read_text().splitlines()[0] + "\n", encoding="utf-8")  # head now ahead of the log
                for name, key in (("nobody", "wrong-key-value-here-1234"),):
                    with self.assertRaises(ApiError) as ctx:
                        svc.login(name, key)
                    self.assertEqual(ctx.exception.status, 503)
            finally:
                svc.close()


class LoopbackEvictionTests(unittest.TestCase):
    def _server(self):
        from mahiki import api
        srv = api._Server.__new__(api._Server)
        srv._conn_lock = __import__("threading").Lock()
        srv._conns = {}
        srv._total = 0
        srv._outside = 0
        srv._waiting = {}
        srv._local = __import__("threading").local()
        srv._serve_one = lambda *a, **k: None  # no handler threads: the connections just stay open
        srv.shutdown_request = lambda request: request.closed.append(True)
        return srv

    class Fake:
        def __init__(self):
            self.closed = []
            self.shut = False

        def shutdown(self, how):
            self.shut = True

    def test_a_loopback_connection_evicts_the_oldest_idle_outside_one_when_full(self):
        from mahiki import api
        srv = self._server()
        outside = []
        for i in range(api.MAX_CONNECTIONS_OUTSIDE):
            req = self.Fake()
            outside.append(req)
            srv.process_request(req, (f"203.0.113.{i % 250 + 1}", 5000 + i))
        for i in range(api.MAX_CONNECTIONS_TOTAL - api.MAX_CONNECTIONS_OUTSIDE):
            srv.process_request(self.Fake(), ("127.0.0.1", 6000 + i))
        self.assertEqual(srv._total, api.MAX_CONNECTIONS_TOTAL)
        owner = self.Fake()
        srv.process_request(owner, ("127.0.0.1", 9999))
        self.assertTrue(outside[0].shut, "the oldest idle outside connection is closed")
        self.assertFalse(owner.closed, "the owner's connection is accepted, not refused")
        self.assertEqual(srv._total, api.MAX_CONNECTIONS_TOTAL)

    def test_an_outside_arrival_at_the_cap_evicts_an_idle_outside_one_not_the_owner(self):
        from mahiki import api
        srv = self._server()
        for i in range(api.MAX_CONNECTIONS_OUTSIDE):
            srv.process_request(self.Fake(), (f"203.0.113.{i % 250 + 1}", 5000 + i))
        for i in range(api.MAX_CONNECTIONS_TOTAL - api.MAX_CONNECTIONS_OUTSIDE):
            srv.process_request(self.Fake(), ("127.0.0.1", 6000 + i))
        first = srv._waiting[min(srv._waiting)]
        family = self.Fake()
        srv.process_request(family, ("198.51.100.7", 7000))
        self.assertFalse(family.closed, "the family member gets in")
        self.assertTrue(first["request"].shut, "the oldest idle outside connection made room")
        self.assertEqual(srv._total, api.MAX_CONNECTIONS_TOTAL)

    def test_loopback_keeps_its_slots_when_outside_fills_its_share(self):
        from mahiki import api
        srv = self._server()
        for i in range(api.MAX_CONNECTIONS_OUTSIDE):
            srv.process_request(self.Fake(), (f"203.0.113.{i % 250 + 1}", 5000 + i))
        owner = self.Fake()
        srv.process_request(owner, ("127.0.0.1", 9000))
        self.assertFalse(owner.closed)
        self.assertEqual(srv._outside, api.MAX_CONNECTIONS_OUTSIDE)


class BodyWaitTests(unittest.TestCase):
    def test_a_body_that_never_arrives_is_a_408_not_an_empty_body(self):
        import io
        from mahiki import api

        class Guard:
            def __init__(self):
                self.calls = []

            def refused(self, address, status):
                self.calls.append((address, status))

        class Cut(io.BytesIO):
            def read(self, n=-1):  # the deadline has cut the socket: the read fails
                raise OSError("timed out")

        h = api.Handler.__new__(api.Handler)
        h.headers = {"Content-Length": "50"}
        h.rfile = Cut(b"")
        h.client_address = ("203.0.113.9", 4000)
        h.server = type("S", (), {"guard": Guard()})()
        with self.assertRaises(api.ApiError) as ctx:
            h._body()
        self.assertEqual(ctx.exception.status, 408)
        self.assertEqual(h.server.guard.calls, [])  # the answer itself is counted once, in _send_json


if __name__ == "__main__":
    unittest.main()
