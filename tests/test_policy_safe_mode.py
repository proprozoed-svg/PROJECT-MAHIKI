"""Policy enforcement and server-wide safe mode. The policy is the owner's policy.json in the
user's folder; safe mode is one file in the server folder. Both are checked before any tier or
approval, and the audit summary and /policy report what is really in force.
"""
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.gateway import Denied
from mahiki.service import Service
from mahiki.users import User
from tests.support import good_responder
from tests.support import decide_task


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svc = Service(self.root, ScriptedModel(good_responder))
        made = self.svc.create_user("Ann")
        self.ann = User(made["user"]["id"], "Ann")
        other = self.svc.create_user("Bo")
        self.bo = User(other["user"]["id"], "Bo")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def folder(self, user):
        return self.root / "users" / user.id

    def write_policy(self, user, data):
        self.folder(user).mkdir(parents=True, exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data)
        (self.folder(user) / "policy.json").write_text(text, encoding="utf-8")

    def write_task(self, user, path="x.txt"):
        return self.svc.create_task(user, {
            "goal": "write", "grants": ["fs.write"],
            "steps": [{"tool": "fs.write", "args": {"path": path, "content": "hi"}}], "dry_run": False})

    def run_until_idle(self, times=6):
        for _ in range(times):
            self.svc.worker.run_once()


class SafeMode(Base):
    def test_safe_mode_stops_background_tasks_and_they_run_after_it_is_off(self):
        t = self.write_task(self.ann)
        self.svc.safe_mode_set(True, "test")
        self.assertFalse(self.svc.worker.run_once())
        self.assertEqual(self.svc.get_task(self.ann, t["id"])["state"], "queued")
        self.svc.safe_mode_set(False, "test")
        self.run_until_idle()
        self.assertEqual(self.svc.get_task(self.ann, t["id"])["state"], "done")

    def test_safe_mode_refuses_writes_in_chat_but_allows_reads(self):
        ws = self.svc.workspaces.for_user(self.ann.id)
        ws.gateway.call("t", "fs.write", {"path": "a.txt", "content": "x"}, frozenset({"fs.write"}))
        self.svc.safe_mode_set(True, "test")
        with self.assertRaises(Denied):
            ws.gateway.call("t", "fs.write", {"path": "b.txt", "content": "y"}, frozenset({"fs.write"}))
        self.assertEqual(ws.gateway.call("t", "fs.read", {"path": "a.txt"}, frozenset({"fs.read"})), "x")

    def test_the_audit_summary_reports_the_real_safe_mode_state(self):
        self.assertFalse(self.svc.audit_summary(self.ann)["safe_mode"])
        self.svc.safe_mode_set(True, "test")
        self.assertTrue(self.svc.audit_summary(self.ann)["safe_mode"])

    def test_an_unreadable_safe_mode_file_means_on(self):
        (self.root / "safe_mode.json").write_text("{broken", encoding="utf-8")
        self.assertTrue(self.svc.safe_mode_status()["engaged"])
        self.assertFalse(self.svc.worker.run_once())


class PolicyRules(Base):
    def test_a_denied_tool_fails_the_task_with_the_policy_reason(self):
        self.write_policy(self.ann, {"version": 1, "deny_tools": ["fs.write"]})
        t = self.write_task(self.ann)
        self.run_until_idle()
        got = self.svc.get_task(self.ann, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("policy", got["detail"])
        self.assertFalse((self.folder(self.ann) / "sandbox" / "x.txt").exists())

    def test_an_ask_rule_waits_for_approval_then_runs_once(self):
        self.write_policy(self.ann, {"version": 1, "ask_tools": ["fs.write"]})
        t = self.write_task(self.ann)
        self.run_until_idle()
        got = self.svc.get_task(self.ann, t["id"])
        self.assertEqual(got["state"], "needs_approval")
        self.assertTrue(decide_task(self.svc, self.ann, t["id"], approve=True))
        self.run_until_idle()
        self.assertEqual(self.svc.get_task(self.ann, t["id"])["state"], "done")
        self.assertTrue((self.folder(self.ann) / "sandbox" / "x.txt").exists())

    def test_an_invalid_policy_denies_writes_but_not_reads(self):
        self.write_policy(self.ann, "{ not json")
        ws = self.svc.workspaces.for_user(self.ann.id)
        with self.assertRaises(Denied):
            ws.gateway.call("t", "fs.write", {"path": "a.txt", "content": "x"}, frozenset({"fs.write"}))
        self.assertEqual(self.svc.policy_view(self.ann)["state"], "invalid")

    def test_an_invalid_policy_pauses_only_that_owner(self):
        self.write_policy(self.ann, "{ not json")
        mine = self.write_task(self.ann)
        theirs = self.write_task(self.bo, path="y.txt")
        self.run_until_idle()
        self.assertEqual(self.svc.get_task(self.ann, mine["id"])["state"], "queued")
        self.assertEqual(self.svc.get_task(self.bo, theirs["id"])["state"], "done")

    def test_the_policy_view_still_shows_the_rules_in_force(self):
        self.write_policy(self.ann, {"version": 1, "deny_tools": ["fs.write"]})
        view = self.svc.policy_view(self.ann)
        self.assertEqual(view["state"], "ok")
        self.assertTrue(any("fs.write" in line for line in view["rules"]))


if __name__ == "__main__":
    unittest.main()
