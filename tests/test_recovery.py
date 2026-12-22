"""Damaged logs: the owner can recover, and nothing healthy is touched. Full connection slots: who gives way."""
import contextlib
import io
import itertools
import json
import os
import tempfile
import threading
import unittest
from collections import OrderedDict
from email.message import Message
from pathlib import Path
from unittest import mock

from mahiki import logregister
from mahiki.__main__ import main
from mahiki.adapters import ScriptedModel
from mahiki.backup import load_key
from mahiki.chainlog import ChainLog, verify_log
from mahiki.journal import Journal, JournalError, head_path, verify
from mahiki.service import Service
from tests.support import good_responder


def cut(path: Path) -> bytes:
    path.write_text(path.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    return path.read_bytes()


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        env = mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home),
                                           "MAHIKI_BACKUP_KEY": str(Path(tmp.name) / "backup.key")})
        env.start()
        self.addCleanup(env.stop)
        self.key = load_key(None, create=True)
        svc = self.open()
        self.user = svc.create_user("Ana")["user"]["id"]
        svc.auth_journal.append("server", "server_started")
        svc.close()
        self.folder = self.home / "users" / self.user
        for n in range(2):
            Journal(self.folder / "journal.jsonl", self.key).append(self.user, "approval_used")
            ChainLog(self.folder / "audit.jsonl").append({"tool": "x", "n": n})

    def open(self):
        return Service(self.home, ScriptedModel(good_responder), journal_key=self.key)

    def recover(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["quarantine-auth-log"]), 0)
        return json.JSONDecoder().raw_decode(out.getvalue())[0]

    def test_a_server_that_refuses_to_start_starts_again(self):
        auth = self.home / "auth.jsonl"
        damaged = cut(auth)
        with self.assertRaises(JournalError):
            self.open()
        report = self.recover()
        self.assertEqual([d["file"] for d in report["details"]], ["auth"])
        self.open().close()
        self.assertTrue(verify(auth, self.key)[0])
        first = json.loads(auth.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((first["event"], first["digest"]), ("log_quarantined", report["details"][0]["sha256"]))
        self.assertIn(damaged, [p.read_bytes() for p in self.home.glob("auth.jsonl.quarantined-*")])

    def test_only_the_damaged_logs_are_touched(self):
        journal, audit = self.folder / "journal.jsonl", self.folder / "audit.jsonl"
        healthy = journal.read_bytes()
        cut(audit)
        report = self.recover()
        self.assertEqual([d["file"] for d in report["details"]], [f"{self.user} audit"])
        self.assertEqual(journal.read_bytes(), healthy)
        self.assertTrue(verify_log(audit)[0])
        self.assertIn(report["details"][0]["sha256"], audit.read_text(encoding="utf-8"))
        self.assertEqual(self.recover()["details"], [], "a second run finds nothing to do")

    def test_a_log_from_before_signing_is_named_and_left_alone(self):
        path = self.folder / "journal.jsonl"
        head = json.loads(head_path(path).read_text())
        head_path(path).write_text(json.dumps({"seq": head["seq"], "hash": head["hash"]}))
        logregister.forget(path)  # written before logs were recorded in the key folder
        before = path.read_bytes()
        report = self.recover()
        self.assertEqual((report["unsigned"], report["details"]), ([f"{self.user} journal"], []))
        self.assertEqual(path.read_bytes(), before)


class LoopbackEvictionTests(unittest.TestCase):
    def _server(self):
        from mahiki import api
        srv = api._Server.__new__(api._Server)
        srv._conn_lock = threading.Lock()
        srv._conns = {}
        srv._total = 0
        srv._outside = 0
        srv._waiting = {}
        srv._unfinished = OrderedDict()
        srv._ids = itertools.count(1)
        srv._local = threading.local()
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
    """A body that never arrives, or stops short, is refused: it is never read as an empty or complete one."""

    def _read(self, body):
        from mahiki import api
        handler = api.Handler.__new__(api.Handler)
        handler.headers = Message()
        handler.headers["Content-Length"] = "50"
        handler.rfile = body
        with self.assertRaises(api.ApiError) as ctx:
            handler._read_raw()
        return ctx.exception.status

    def test_a_body_that_times_out(self):
        class Cut(io.BytesIO):
            def read(self, n=-1):
                raise TimeoutError("timed out")
        self.assertEqual(self._read(Cut()), 408)

    def test_a_body_that_stops_short(self):
        self.assertEqual(self._read(io.BytesIO(b"{}")), 408)

    def test_it_counts_towards_a_ban(self):
        from mahiki.defence import PROBE_STATUSES
        self.assertIn(408, PROBE_STATUSES)


if __name__ == "__main__":
    unittest.main()
