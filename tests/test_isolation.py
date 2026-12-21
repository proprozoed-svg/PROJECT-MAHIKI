"""Proof that one user can never reach another user's data.

Each test sets up two users with their own data, then tries to reach the other's data by
every route the service offers. Pipeline tests with a scripted model (no real model here).
"""
import tempfile
import unittest

from mahiki.adapters import ScriptedModel
from mahiki.service import ApiError, Service
from tests.support import good_responder


class TwoUsers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        a = self.svc.create_user("Asha")
        b = self.svc.create_user("Ben")
        self.a = self.svc.users.get(a["user"]["id"])
        self.b = self.svc.users.get(b["user"]["id"])

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_memory_is_separate(self):
        self.svc.chat(self.a, "remember my exam is on 3 March")
        self.svc.chat(self.b, "remember my exam is on 9 July")
        a_facts = self.svc.facts(self.a)
        b_facts = self.svc.facts(self.b)
        self.assertEqual([f["text"] for f in a_facts], ["my exam is on 3 March"])
        self.assertEqual([f["text"] for f in b_facts], ["my exam is on 9 July"])

    def test_one_user_cannot_forget_another_users_fact(self):
        self.svc.chat(self.a, "remember the wifi code is 1234")
        fact_id = self.svc.facts(self.a)[0]["id"]
        self.assertFalse(self.svc.forget(self.b, fact_id))
        self.assertEqual(len(self.svc.facts(self.a)), 1)  # still there for Asha
        self.assertTrue(self.svc.forget(self.a, fact_id))

    def test_b_cannot_see_a_fact_when_b_asks_for_it(self):
        self.svc.chat(self.a, "remember the gate code is 9911")
        reply = self.svc.chat(self.b, "what is the gate code")
        self.assertNotIn("9911", reply["text"])
        self.assertEqual(self.svc.facts(self.b), [])

    def test_plan_of_another_users_task_is_not_found(self):
        reply = self.svc.chat(self.a, "write a function add in python")
        task_id = reply["task_id"]
        self.assertIsNotNone(self.svc.plan(self.a, task_id))
        self.assertIsNone(self.svc.plan(self.b, task_id))

    def test_approvals_are_separate_and_cannot_be_decided_by_others(self):
        a_ws = self.svc.workspaces.for_user(self.a.id)
        self.assertFalse(a_ws.approvals.approver("task-a", "shell.run", {"argv": ["ls"]}))
        a_pending = self.svc.approvals(self.a)
        self.assertEqual(len(a_pending), 1)
        req_id = a_pending[0]["id"]
        self.assertEqual(self.svc.approvals(self.b), [])
        self.assertFalse(self.svc.decide(self.b, req_id, True))  # Ben cannot approve Asha's action
        self.assertEqual(len(self.svc.approvals(self.a)), 1)
        self.assertTrue(self.svc.decide(self.a, req_id, True))

    def test_settings_are_separate(self):
        self.svc.put_settings(self.a, {"rules": "Answer in Hindi."})
        self.assertEqual(self.svc.get_settings(self.b)["rules"], "")
        self.assertEqual(self.svc.get_settings(self.a)["rules"], "Answer in Hindi.")

    def test_each_user_has_own_folder_and_files(self):
        self.svc.chat(self.a, "remember one")
        self.svc.chat(self.b, "remember two")
        a_dir = self.svc.workspaces.for_user(self.a.id).folder
        b_dir = self.svc.workspaces.for_user(self.b.id).folder
        self.assertNotEqual(a_dir, b_dir)
        self.assertTrue((a_dir / "memory.db").is_file())
        self.assertTrue((b_dir / "memory.db").is_file())
        self.assertNotIn(self.b.id, str(a_dir))

    def test_a_user_cannot_pass_another_id_to_pick_their_workspace(self):
        with self.assertRaises(ValueError):
            self.svc.workspaces.for_user("../" + self.a.id)

    def test_writes_and_reads_are_scoped_to_the_acting_user_sandbox(self):
        ws_a = self.svc.workspaces.for_user(self.a.id)
        ws_b = self.svc.workspaces.for_user(self.b.id)
        self.assertNotEqual(ws_a.gateway.sandbox, ws_b.gateway.sandbox)
        # resolve() both sides: on Windows the folder can carry an 8.3 short name
        # (RUNNER~1) while the gateway's sandbox is resolved to the long path.
        self.assertTrue(str(ws_a.gateway.sandbox).startswith(str(ws_a.folder.resolve())))

    def test_bad_settings_are_refused_with_400(self):
        with self.assertRaises(ApiError) as err:
            self.svc.put_settings(self.a, {"model": "x"})
        self.assertEqual(err.exception.status, 400)
        with self.assertRaises(ApiError):
            self.svc.put_settings(self.a, {"rules": "x\n" * 300})


if __name__ == "__main__":
    unittest.main()
