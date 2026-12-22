"""Routes the desktop app's live tests need: approval action_hash (refuses a changed action),
expires_in on approvals, the no-answer window setting, GET /policy and GET /audit/summary.
"""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.approvals import ApprovalQueue, action_hash, no_answer_seconds
from mahiki.policy import starter
from mahiki.service import ApiError, Service
from mahiki.users import User
from tests.support import device_headers, good_responder

ADMIN = "adm_desktop_routes_test_key_0123"


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svc = Service(self.root, ScriptedModel(good_responder))
        made = self.svc.create_user("Ann")
        self.key = made["key"]
        self.ann = User(made["user"]["id"], "Ann")
        self.server = make_server(self.svc, port=0, admin_key=ADMIN)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.token = self.svc.login("Ann", self.key)["token"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.svc.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, token=..., headers=None):
        token = self.token if token is ... else token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"X-Requested-With": "mahiki", "Content-Type": "application/json", "Host": "127.0.0.1",
             **device_headers(self.svc, path, body, token), **(headers or {})}
        if token:
            h["Authorization"] = "Bearer " + token
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def waiting_task(self):
        t = self.svc.create_task(self.ann, {
            "goal": "delete a file", "grants": ["fs.delete"],
            "steps": [{"tool": "fs.delete", "args": {"path": "old.txt"}}], "dry_run": False})
        self.svc.worker.run_once()
        return t["id"]


class TaskApprovalHash(_Base):
    def test_approving_with_the_hash_of_the_shown_action_runs_the_task(self):
        tid = self.waiting_task()
        shown = self.svc.get_task(self.ann, tid)["pending_approval"]["action"]
        status, _ = self.call("POST", f"/api/v1/tasks/{tid}/decide",
                              {"decision": "approve", "key": self.key, "action_hash": action_hash(shown)})
        self.assertEqual(status, 200)
        self.assertEqual(self.svc.get_task(self.ann, tid)["state"], "queued")

    def test_a_changed_action_is_refused_and_nothing_is_approved(self):
        tid = self.waiting_task()
        status, body = self.call("POST", f"/api/v1/tasks/{tid}/decide",
                                 {"decision": "approve", "key": self.key, "action_hash": "0" * 64})
        self.assertEqual(status, 409)
        self.assertIn("nothing was approved", body["error"])
        self.assertEqual(self.svc.get_task(self.ann, tid)["state"], "needs_approval")

    def test_a_malformed_hash_is_a_bad_request(self):
        tid = self.waiting_task()
        status, _ = self.call("POST", f"/api/v1/tasks/{tid}/decide",
                              {"decision": "approve", "key": self.key, "action_hash": "not-a-hash"})
        self.assertEqual(status, 400)

    def test_a_tier_three_approval_without_the_hash_is_refused(self):
        tid = self.waiting_task()
        status, body = self.call("POST", f"/api/v1/tasks/{tid}/decide", {"decision": "approve", "key": self.key})
        self.assertEqual(status, 400)
        self.assertIn("action_hash", body["error"])
        self.assertEqual(self.svc.get_task(self.ann, tid)["state"], "needs_approval")

    def test_a_chat_tier_three_approval_without_the_hash_is_refused(self):
        queue = self.svc.workspaces.approvals_for(self.ann.id)
        queue.approver("t1", "fs.delete", {"path": "b.txt"})
        rid = queue.pending()[0].id
        status, _ = self.call("POST", f"/api/v1/approvals/{rid}", {"decision": "approve", "key": self.key})
        self.assertEqual(status, 400)
        self.assertEqual(len(queue.pending()), 1)

    def test_a_deny_needs_no_hash(self):
        tid = self.waiting_task()
        status, _ = self.call("POST", f"/api/v1/tasks/{tid}/decide", {"decision": "deny"})
        self.assertEqual(status, 200)

    def test_waiting_tasks_show_expires_in(self):
        tid = self.waiting_task()
        expires = self.svc.get_task(self.ann, tid)["pending_approval"]["expires_in"]
        self.assertTrue(0 < expires <= 300)


class ChatApprovalHash(_Base):
    def test_a_chat_approval_checks_the_hash_and_lists_expires_in(self):
        queue = self.svc.workspaces.approvals_for(self.ann.id)
        queue.approver("t1", "fs.delete", {"path": "a.txt"})
        listed = self.call("GET", "/api/v1/approvals")[1]["pending"]
        self.assertEqual(len(listed), 1)
        self.assertTrue(0 < listed[0]["expires_in"] <= 300)
        rid = listed[0]["id"]
        status, _ = self.call("POST", f"/api/v1/approvals/{rid}",
                              {"decision": "approve", "key": self.key, "action_hash": "f" * 64})
        self.assertEqual(status, 409)
        self.assertEqual(len(queue.pending()), 1)
        status, _ = self.call("POST", f"/api/v1/approvals/{rid}",
                              {"decision": "approve", "key": self.key, "action_hash": action_hash(listed[0]["action"])})
        self.assertEqual(status, 200)


class NoAnswerWindow(unittest.TestCase):
    def test_the_window_comes_from_the_environment_and_is_checked(self):
        self.assertEqual(no_answer_seconds({}), 300)
        self.assertEqual(no_answer_seconds({"MAHIKI_APPROVAL_NO_ANSWER_S": "2"}), 2)
        for bad in ("0", "x", "90000"):
            with self.assertRaises(ValueError):
                no_answer_seconds({"MAHIKI_APPROVAL_NO_ANSWER_S": bad})

    def test_a_short_window_denies_a_chat_approval_once_it_passes(self):
        now = [100.0]
        q = ApprovalQueue(tiers={"fs.delete": 3}, clock=lambda: now[0], ttl=2)
        q.approver("t", "fs.delete", {"path": "x"})
        rid = q.pending()[0].id
        now[0] += 3
        self.assertEqual(q.pending(), [])
        self.assertFalse(q.decide(rid, True))

    def test_the_service_uses_the_environment_window(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"MAHIKI_APPROVAL_NO_ANSWER_S": "7"}):
            svc = Service(d, ScriptedModel(good_responder))
            try:
                self.assertEqual(svc.background.approval_ttl, 7)
            finally:
                svc.close()


class PolicyAndAudit(_Base):
    def test_policy_with_no_file_says_no_rules_are_set(self):
        status, body = self.call("GET", "/api/v1/policy")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "none")
        self.assertIsNone(body["problem"])
        self.assertTrue(body["rules"])

    def test_policy_with_a_valid_file_is_ok(self):
        folder = self.svc.workspaces.root / self.ann.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "policy.json").write_text(json.dumps(starter("UTC")), encoding="utf-8")
        status, body = self.call("GET", "/api/v1/policy")
        self.assertEqual((status, body["state"]), (200, "ok"))

    def test_an_invalid_policy_file_shows_no_rules(self):
        folder = self.svc.workspaces.root / self.ann.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "policy.json").write_text("{ not json", encoding="utf-8")
        status, body = self.call("GET", "/api/v1/policy")
        self.assertEqual(body["state"], "invalid")
        self.assertEqual(body["rules"], [])
        self.assertTrue(body["problem"])

    def test_policy_cannot_be_changed_over_the_api(self):
        self.assertIn(self.call("PUT", "/api/v1/policy", {"x": 1})[0], (404, 405))
        self.assertIn(self.call("POST", "/api/v1/policy", {"x": 1})[0], (404, 405))

    def test_policy_and_audit_need_a_session(self):
        self.assertEqual(self.call("GET", "/api/v1/policy", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/api/v1/audit/summary", token=None)[0], 401)

    def test_audit_summary_has_the_contract_fields_and_nothing_else(self):
        status, body = self.call("GET", "/api/v1/audit/summary")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"tools", "approvals", "denials", "egress_hosts",
                                     "limit_refusals", "chain_ok", "safe_mode"})
        self.assertEqual(set(body["approvals"]), {"asked", "approved", "denied"})
        self.assertTrue(body["chain_ok"])


if __name__ == "__main__":
    unittest.main()
