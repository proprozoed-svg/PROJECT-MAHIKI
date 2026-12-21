"""Tier-3 path: 'delete <path>' asks first, runs only after Approve for that exact action, once.

Deny or no answer blocks it. Another user cannot decide it. Pipeline tests with a scripted model.
"""
import tempfile
import unittest
from tests.conv_helper import chat_in_conversation

from mahiki.adapters import ScriptedModel
from mahiki.service import Service
from tests.support import good_responder
import tests.keycheck_bypass  # noqa: F401  (approval logic tests; see the helper)


class Tier3Delete(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.a = self.svc.users.get(self.svc.create_user("Asha")["user"]["id"])
        self.b = self.svc.users.get(self.svc.create_user("Ben")["user"]["id"])
        self.ws_a = self.svc.workspaces.for_user(self.a.id)
        self.ws_b = self.svc.workspaces.for_user(self.b.id)

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def put(self, ws, name="note.txt", text="hello"):
        (ws.gateway.sandbox / name).write_text(text, encoding="utf-8")
        return ws.gateway.sandbox / name

    def pending(self, user):
        return self.svc.approvals(user)

    def test_first_send_asks_and_deletes_nothing(self):
        f = self.put(self.ws_a)
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertEqual(reply["state"], "needs_approval")
        self.assertTrue(f.exists())
        pending = self.pending(self.a)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["tool"], "fs.delete")
        self.assertEqual(pending[0]["tier"], 3)

    def test_approve_then_send_again_runs_once(self):
        f = self.put(self.ws_a)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        req = self.pending(self.a)[0]["id"]
        self.assertTrue(self.svc.decide(self.a, req, True))
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertEqual(reply["state"], "done")
        self.assertFalse(f.exists())
        self.assertEqual(self.pending(self.a), [])

    def test_approval_is_used_once(self):
        f = self.put(self.ws_a)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.svc.decide(self.a, self.pending(self.a)[0]["id"], True)
        chat_in_conversation(self.svc, self.a, "delete note.txt")  # runs
        self.put(self.ws_a)  # same file again
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")  # no new approval: must ask again
        self.assertEqual(reply["state"], "needs_approval")
        self.assertTrue(f.exists())

    def test_deny_blocks_the_action(self):
        f = self.put(self.ws_a)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertTrue(self.svc.decide(self.a, self.pending(self.a)[0]["id"], False))
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertEqual(reply["state"], "needs_approval")  # a new request, not a run
        self.assertTrue(f.exists())

    def test_no_answer_blocks_the_action(self):
        f = self.put(self.ws_a)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertEqual(reply["state"], "needs_approval")
        self.assertTrue(f.exists())

    def test_another_user_cannot_decide_it(self):
        f = self.put(self.ws_a)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        req = self.pending(self.a)[0]["id"]
        self.assertFalse(self.svc.decide(self.b, req, True))
        self.assertEqual(len(self.pending(self.a)), 1)
        self.assertEqual(self.pending(self.b), [])
        reply = chat_in_conversation(self.svc, self.a, "delete note.txt")
        self.assertEqual(reply["state"], "needs_approval")  # still not approved
        self.assertTrue(f.exists())

    def test_another_users_approval_does_not_delete_their_file(self):
        mine = self.put(self.ws_a)
        theirs = self.put(self.ws_b)
        chat_in_conversation(self.svc, self.a, "delete note.txt")
        chat_in_conversation(self.svc, self.b, "delete note.txt")
        self.svc.decide(self.a, self.pending(self.a)[0]["id"], True)
        self.assertEqual(chat_in_conversation(self.svc, self.a, "delete note.txt")["state"], "done")
        self.assertFalse(mine.exists())
        self.assertTrue(theirs.exists())  # Ben's file, same name, untouched
        self.assertEqual(len(self.pending(self.b)), 1)  # Ben's request is still waiting

    def test_escaping_path_is_refused_before_anyone_is_asked(self):
        reply = chat_in_conversation(self.svc, self.a, "delete ../outside.txt")
        self.assertEqual(reply["state"], "rejected")
        self.assertEqual(self.pending(self.a), [])

    def test_folder_is_not_deleted(self):
        (self.ws_a.gateway.sandbox / "docs").mkdir()
        chat_in_conversation(self.svc, self.a, "delete docs")
        self.svc.decide(self.a, self.pending(self.a)[0]["id"], True)
        reply = chat_in_conversation(self.svc, self.a, "delete docs")
        self.assertEqual(reply["state"], "rejected")
        self.assertTrue((self.ws_a.gateway.sandbox / "docs").is_dir())


if __name__ == "__main__":
    unittest.main()
