"""Fixes from the advisor attack plan (docs/review/backend_attack_plan.md).

Each group names the plan item it covers. Each test fails on the code before its fix.
  W1  disable and delete stop background tasks, clear approvals, and never re-create a folder
  W2  a torn last journal line is moved aside on the next write; the server still starts
  W4  approving a tier-3 action needs the user's key again; approvals expire; pending requests are capped
  W5  request framing: bodies are read on every method; chunked and conflicting lengths are refused
  Should-fix: failed-login journal lines are capped; sandbox has a quota; models.json is private;
              MAHIKI_LOCAL_URL must be loopback
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki import gateway as gateway_module
from tests.support import device_headers
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.approvals import ApprovalQueue

MAX_PENDING = 50  # the cap the fix adds to mahiki/approvals.py
from mahiki.gateway import Denied, ToolGateway
from mahiki.journal import Journal, verify
from mahiki.service import ApiError, Service
from mahiki.users import User
from mahiki.workspace import UserGone
from mahiki.models import build_models
from mahiki.model_config import save_model
from tests.support import decide_task

ADMIN = "adm_advisor_fix_test_key_123456"


def _model(system: str, user: str) -> str:
    return ""


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.svc = Service(self.root, ScriptedModel(_model))
        made = self.svc.create_user("Alice")
        self.alice = User(made["user"]["id"], "Alice")
        self.alice_key = made["key"]

    def tearDown(self) -> None:
        self.svc.close()
        self._tmp.cleanup()

    def queued_write(self, user: User, name: str = "x.txt") -> dict:
        return self.svc.create_task(user, {
            "goal": "write a file",
            "grants": ["fs.write"],
            "steps": [{"tool": "fs.write", "args": {"path": name, "content": "hi"}}],
            "dry_run": False,
        })

    def serve(self):
        server = make_server(self.svc, "127.0.0.1", 0, admin_key=ADMIN)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return server.server_address[1]


class W1Lifecycle(_Base):
    def test_disable_cancels_a_queued_task_and_it_never_writes(self) -> None:
        t = self.queued_write(self.alice)
        self.svc.set_user_disabled("Alice", True)
        self.svc.worker.run_once()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")
        self.assertFalse((self.root / "users" / self.alice.id / "sandbox" / "x.txt").exists())

    def test_delete_cancels_queued_work_and_the_folder_stays_gone(self) -> None:
        self.queued_write(self.alice)
        self.svc.workspaces.for_user(self.alice.id)  # the folder exists before the delete
        self.svc.delete_user("Alice", "Alice")
        self.svc.worker.run_once()
        self.assertFalse((self.root / "users" / self.alice.id).exists())

    def test_delete_removes_task_rows_and_pending_approvals(self) -> None:
        self.queued_write(self.alice)
        self.svc.delete_user("Alice", "Alice")
        import sqlite3
        db = sqlite3.connect(str(self.root / "background.db"))
        rows = db.execute("SELECT COUNT(*) FROM bg_tasks WHERE owner = ?", (self.alice.id,)).fetchone()[0]
        db.close()
        self.assertEqual(rows, 0)

    def test_a_deleted_user_cannot_bring_their_state_back(self) -> None:
        self.svc.delete_user("Alice", "Alice")
        with self.assertRaises(UserGone):
            self.svc.workspaces.approvals_for(self.alice.id)
        with self.assertRaises(UserGone):
            self.svc.workspaces.journal_for(self.alice.id)
        with self.assertRaises(UserGone):
            self.svc.workspaces.ensure_folder(self.alice.id)
        self.assertFalse((self.root / "users" / self.alice.id).exists())

    def test_disable_clears_pending_chat_approvals(self) -> None:
        q = self.svc.workspaces.approvals_for(self.alice.id)
        q.approver("t1", "fs.delete", {"path": "a.txt"})
        self.assertEqual(len(q.pending()), 1)
        self.svc.set_user_disabled("Alice", True)
        self.assertEqual(q.pending(), [])


class W2Journal(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_torn_last_line_does_not_stop_the_service(self) -> None:
        Service(self.root, ScriptedModel(_model)).create_user("Alice")
        path = self.root / "auth.jsonl"
        path.write_text(path.read_text() + '{"seq": 99, "trunc', encoding="utf-8")
        svc = Service(self.root, ScriptedModel(_model))  # must not raise
        svc.create_user("Bob")
        svc.close()
        self.assertEqual(verify(path), (True, 4))  # two lines a user; the fragment is gone from the chain
        moved = path.with_name(path.name + ".torn")
        self.assertIn('{"seq": 99, "trunc', moved.read_text(encoding="utf-8"))

    def test_an_unterminated_good_line_keeps_the_chain_when_appended_to(self) -> None:
        path = self.root / "j.jsonl"
        j = Journal(path)
        j.append("a", "one")
        path.write_text(path.read_text().rstrip("\n"), encoding="utf-8")  # last newline lost
        Journal(path).append("a", "two")
        self.assertEqual(verify(path), (True, 2))

    def test_a_missing_head_file_is_reported_when_records_exist(self) -> None:
        path = self.root / "j.jsonl"
        Journal(path).append("a", "one")
        path.with_name(path.name + ".head").unlink()
        self.assertFalse(verify(path)[0])


class W4Approvals(_Base):
    def _waiting(self) -> dict:
        t = self.svc.create_task(self.alice, {
            "goal": "delete a file",
            "grants": ["fs.delete"],
            "steps": [{"tool": "fs.delete", "args": {"path": "old.txt"}}],
            "dry_run": False,
        })
        self.svc.worker.run_once()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "needs_approval")
        return t

    def test_an_approval_expires_and_then_denies(self) -> None:
        now = [1000.0]
        self.svc.background.clock = lambda: now[0]
        t = self._waiting()
        now[0] += 11 * 60
        with self.assertRaises(ApiError) as ctx:
            decide_task(self.svc, self.alice, t["id"], approve=True)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")

    def test_the_worker_expires_a_waiting_approval_without_a_decision(self) -> None:
        now = [1000.0]
        self.svc.background.clock = lambda: now[0]
        t = self._waiting()
        now[0] += 11 * 60
        self.svc.worker.run_once()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")

    def test_pending_approval_requests_are_capped(self) -> None:
        q = ApprovalQueue(tiers={"fs.delete": 3})
        for i in range(MAX_PENDING * 3):
            q.approver("t", "fs.delete", {"path": f"f{i}.txt"})
        self.assertLessEqual(len(q.pending()), MAX_PENDING)

    def _post(self, port: int, path: str, body: dict, token: str) -> int:
        # A fresh connection per request: an error answer closes its connection, by design.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("POST", path, json.dumps(body), {
            "Host": "127.0.0.1", "Content-Type": "application/json",
            "X-Requested-With": "mahiki", "Authorization": f"Bearer {token}",
            **device_headers(self.svc, path, body, token)})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status

    def test_approving_over_http_needs_the_users_key_again(self) -> None:
        t = self._waiting()
        port = self.serve()
        token = self.svc.login("Alice", self.alice_key)["token"]
        path = f"/api/v1/tasks/{t['id']}/decide"
        self.assertEqual(self._post(port, path, {"decision": "approve"}, token), 403)
        self.assertEqual(self._post(port, path, {"decision": "approve", "key": "wrong"}, token), 403)
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "needs_approval")
        shown = self.svc.get_task(self.alice, t["id"])["pending_approval"]["action"]
        from mahiki.approvals import action_hash
        self.assertEqual(self._post(port, path, {"decision": "approve", "key": self.alice_key,
                                                  "action_hash": action_hash(shown)}, token), 200)
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "queued")

    def test_a_denial_needs_no_key(self) -> None:
        t = self._waiting()
        port = self.serve()
        token = self.svc.login("Alice", self.alice_key)["token"]
        self.assertEqual(self._post(port, f"/api/v1/tasks/{t['id']}/decide", {"decision": "deny"}, token), 200)


class W5Framing(_Base):
    def raw(self, port: int, data: bytes, wait: float = 0.6) -> str:
        sock = socket.create_connection(("127.0.0.1", port))
        sock.settimeout(wait)
        sock.sendall(data)
        buf = b""
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
        except socket.timeout:
            pass
        sock.close()
        return buf.decode("utf-8", "replace")

    def test_a_get_with_a_body_gets_one_answer(self) -> None:
        port = self.serve()
        inner = b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
        req = (b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n\r\n" % len(inner)) + inner
        self.assertEqual(self.raw(port, req).count("HTTP/1.1 "), 1)

    def test_a_chunked_request_is_refused_and_the_rest_is_not_served(self) -> None:
        port = self.serve()
        inner = b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
        req = (b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n"
               b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n") + inner
        out = self.raw(port, req)
        self.assertEqual(out.count("HTTP/1.1 "), 1)
        self.assertIn("501", out.split("\r\n", 1)[0])

    def test_conflicting_content_lengths_are_refused(self) -> None:
        port = self.serve()
        req = (b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n"
               b"Content-Length: 2\r\nContent-Length: 40\r\n\r\n{}")
        out = self.raw(port, req)
        self.assertIn("400", out.split("\r\n", 1)[0])

    def test_a_post_body_still_works(self) -> None:
        port = self.serve()
        body = json.dumps({"name": "Alice", "key": "nope"}).encode()
        req = (b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n"
               b"Content-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body)) + body
        self.assertIn("401", self.raw(port, req).split("\r\n", 1)[0])


class ShouldFix(_Base):
    def test_failed_logins_write_a_capped_number_of_journal_lines(self) -> None:
        for _ in range(300):
            with self.assertRaises(ApiError):
                self.svc.login("Alice", "wrong", "1.2.3.4")
        lines = [ln for ln in (self.root / "auth.jsonl").read_text().splitlines() if ln]
        self.assertLess(len(lines), 60)
        self.assertTrue(verify(self.root / "auth.jsonl")[0])

    def test_the_sandbox_has_a_quota(self) -> None:
        gw = ToolGateway(self.root / "qsb")
        with mock.patch.object(gateway_module, "SANDBOX_QUOTA_BYTES", 2000):
            gw.call("t1", "fs.write", {"path": "a.txt", "content": "x" * 1500}, frozenset({"fs.write"}))
            with self.assertRaises(Denied):
                gw.call("t1", "fs.write", {"path": "b.txt", "content": "x" * 1000}, frozenset({"fs.write"}))
            # Overwriting the same file does not count twice.
            gw.call("t1", "fs.write", {"path": "a.txt", "content": "y" * 1500}, frozenset({"fs.write"}))

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX-only")
    def test_models_json_is_private(self) -> None:
        home = self.root / "home"
        old = os.umask(0o022)  # a typical user umask, which the server's own setup would otherwise hide
        try:
            save_model(home, "chat", "qwen3.5:9b")
        finally:
            os.umask(old)
        self.assertEqual((home / "models.json").stat().st_mode & 0o077, 0)

    def test_the_local_model_url_must_be_loopback(self) -> None:
        with self.assertRaises(ValueError):
            build_models({"MAHIKI_LOCAL_URL": "http://evil.example:11434"}, {})
        build_models({"MAHIKI_LOCAL_URL": "http://127.0.0.1:11434"}, {})


if __name__ == "__main__":
    unittest.main()
