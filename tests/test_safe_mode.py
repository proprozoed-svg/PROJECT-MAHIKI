"""Server-wide safe mode: tier 0 only for every user, background paused, survives restarts, journaled,
shown in /status and the audit summary, and it does not touch other users' data or the kill switch."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki import safe_mode
from mahiki.adapters import ScriptedModel
from mahiki.journal import verify as journal_verify
from mahiki.api import make_server
from mahiki.service import ApiError, Service
from mahiki.users import User
from tests.support import device_headers


def _model(system, messages):
    return "ok"


class SafeModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svc = Service(self.root, ScriptedModel(_model))
        made = self.svc.create_user("Alice")
        self.alice = User(id=made["user"]["id"], name="Alice")
        bob = self.svc.create_user("Bob")
        self.bob = User(id=bob["user"]["id"], name="Bob")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_missing_file_means_off(self):
        self.assertFalse(safe_mode.engaged(self.svc.workspaces.root))
        self.assertFalse(self.svc.safe_mode_status()["engaged"])

    def test_on_blocks_tier_one_and_up_for_every_user(self):
        self.svc.safe_mode_set(True, "owner")
        for user in (self.alice, self.bob):
            with self.svc.workspaces.locked(user.id) as ws:
                verdict, reason = ws.policy.decide("fs.write", 1, "t1")
                self.assertEqual(verdict, "deny")
                self.assertIn("safe mode", reason)
                self.assertEqual(ws.policy.decide("fs.read", 0, "t2")[0], "allow")

    def test_off_restores_normal_rules(self):
        self.svc.safe_mode_set(True, "owner")
        self.svc.safe_mode_set(False, "owner")
        with self.svc.workspaces.locked(self.alice.id) as ws:
            self.assertEqual(ws.policy.decide("fs.write", 1, "t")[0], "allow")

    def test_survives_restart(self):
        self.svc.safe_mode_set(True, "owner")
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.assertTrue(self.svc.safe_mode_status()["engaged"])
        with self.svc.workspaces.locked(self.alice.id) as ws:
            self.assertEqual(ws.policy.decide("fs.write", 1, "t")[0], "deny")

    def test_corrupt_file_fails_closed(self):
        self.svc.workspaces.home.mkdir(parents=True, exist_ok=True)
        (self.svc.workspaces.home / safe_mode.SAFE_FILE).write_text("{not json", encoding="utf-8")
        status = self.svc.safe_mode_status()
        self.assertTrue(status["engaged"])
        self.assertTrue(status["problem"])
        self.assertNotIn(str(self.root), json.dumps(status))
        self.svc.safe_mode_set(False, "owner")  # the owner turns it off; a bad file is replaced
        self.assertFalse(self.svc.safe_mode_status()["engaged"])

    def test_background_queue_waits_while_on(self):
        self.svc.safe_mode_set(True, "owner")
        task = self.svc.create_task(self.alice, {"goal": "x", "steps": [{"tool": "fs.read", "args": {"path": "a"}}],
                                                 "grants": ["fs.read"]})
        for _ in range(5):
            self.svc.worker.run_once()
        self.assertEqual(self.svc.get_task(self.alice, task["id"])["state"], "queued")
        self.svc.safe_mode_set(False, "owner")
        for _ in range(20):
            if not self.svc.worker.run_once():
                break
        self.assertNotEqual(self.svc.get_task(self.alice, task["id"])["state"], "queued")

    def test_kill_switch_and_safe_mode_are_independent(self):
        self.svc.safe_mode_set(True, "owner")
        self.svc.kill_set_global(True, "owner")
        self.svc.kill_set_global(False, "owner")
        self.assertTrue(self.svc.safe_mode_status()["engaged"], "kill switch off must not clear safe mode")
        self.svc.safe_mode_set(False, "owner")
        self.svc.kill_set_global(True, "owner")
        self.assertFalse(self.svc.safe_mode_status()["engaged"])
        self.assertTrue(self.svc.kill_status()["engaged"])

    def test_changes_are_journaled(self):
        self.svc.safe_mode_set(True, "local command line")
        self.svc.safe_mode_set(False, "local command line")
        text = self.svc.auth_journal.path.read_text(encoding="utf-8")
        self.assertIn("safe_mode_on", text)
        self.assertIn("safe_mode_off", text)
        intact, _ = journal_verify(self.svc.auth_journal.path)
        self.assertTrue(intact)

    def test_audit_summary_shows_state_for_each_user_without_other_data(self):
        self.svc.safe_mode_set(True, "owner")
        self.assertTrue(self.svc.audit_summary(self.bob)["safe_mode"])
        self.assertTrue(self.svc.audit_summary(self.alice)["safe_mode"])
        self.svc.safe_mode_set(False, "owner")
        self.assertFalse(self.svc.audit_summary(self.bob)["safe_mode"])

    def test_status_route_shows_flag_and_only_to_signed_in_users(self):
        server = make_server(self.svc, port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            key = self.svc.users.create("Cy")[1]
            token = self.svc.login("Cy", key)["token"]

            def status(tok=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                headers = {"X-Requested-With": "mahiki", **device_headers(self.svc, token=tok)}
                if tok:
                    headers["Authorization"] = "Bearer " + tok
                conn.request("GET", "/api/v1/status", headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                conn.close()
                return resp.status, data

            self.assertEqual(status()[0], 401)
            self.svc.safe_mode_set(True, "owner")
            code, data = status(token)
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(data)["safe_mode"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
