"""Per-user conversation history: isolation, caps, redaction, delete, and chat with a conversation id.

Pipeline tests with a scripted model. The model's prompt is recorded so tests can see what
history it was given. No real model is used.
"""
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.history import MAX_CONVERSATIONS, MAX_TEXT, MAX_TURNS, redact
from mahiki.service import ApiError, Service
from tests.support import good_responder


class Recording:
    """A scripted model that keeps every prompt it was sent."""

    def __init__(self):
        self.prompts = []

    def __call__(self, system, user):
        self.prompts.append(user)
        return good_responder(system, user)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rec = Recording()
        self.svc = Service(self.root, ScriptedModel(self.rec))
        self.a = self.svc.users.get(self.svc.create_user("Asha")["user"]["id"])
        self.b = self.svc.users.get(self.svc.create_user("Ben")["user"]["id"])

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def folder(self, user):
        return self.svc.workspaces.for_user(user.id).folder

    # --- basics ----------------------------------------------------------------

    def test_new_conversation_then_chat_is_stored_in_it(self):
        cid = self.svc.new_conversation(self.a)["id"]
        reply = self.svc.chat(self.a, "explain what a verb is", cid)
        self.assertEqual(reply["conversation"], cid)
        conv = self.svc.get_conversation(self.a, cid)
        self.assertEqual([t["role"] for t in conv["turns"]], ["user", "assistant"])
        self.assertEqual(conv["turns"][0]["text"], "explain what a verb is")
        self.assertEqual(conv["title"], "explain what a verb is")

    def test_list_shows_only_my_conversations_newest_first(self):
        first = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "first", first)
        second = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "second", second)
        self.assertEqual([c["id"] for c in self.svc.list_conversations(self.a)], [second, first])
        self.assertEqual(self.svc.list_conversations(self.b), [])

    def test_message_without_conversation_is_not_kept(self):
        self.svc.chat(self.a, "a one-off question")
        self.assertEqual(self.svc.list_conversations(self.a), [])

    def test_chat_with_an_unknown_conversation_is_404(self):
        with self.assertRaises(ApiError) as err:
            self.svc.chat(self.a, "hi", "0" * 32)
        self.assertEqual(err.exception.status, 404)

    # --- isolation ---------------------------------------------------------------

    def test_another_user_cannot_read_delete_or_chat_into_my_conversation(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "my secret plan is blue", cid)
        self.assertIsNone(self.svc.get_conversation(self.b, cid))
        self.assertFalse(self.svc.delete_conversation(self.b, cid))
        with self.assertRaises(ApiError) as err:
            self.svc.chat(self.b, "hello", cid)
        self.assertEqual(err.exception.status, 404)
        self.assertIsNotNone(self.svc.get_conversation(self.a, cid))  # still there for Asha

    def test_my_chat_never_sees_another_users_turns(self):
        a_cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "my favourite colour is teal", a_cid)
        b_cid = self.svc.new_conversation(self.b)["id"]
        self.rec.prompts.clear()
        self.svc.chat(self.b, "what is my favourite colour", b_cid)
        self.assertTrue(self.rec.prompts)
        self.assertFalse(any("teal" in p for p in self.rec.prompts))

    def test_each_conversation_has_its_own_history(self):
        one = self.svc.new_conversation(self.a)["id"]
        two = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "my colour is teal", one)
        self.rec.prompts.clear()
        self.svc.chat(self.a, "what did I say", two)
        self.assertFalse(any("teal" in p for p in self.rec.prompts))
        self.rec.prompts.clear()
        self.svc.chat(self.a, "what did I say", one)
        self.assertTrue(any("teal" in p for p in self.rec.prompts))

    def test_history_lives_in_the_users_own_folder(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "marker alpha", cid)
        self.assertTrue((self.folder(self.a) / "conversations.db").is_file())
        b_file = self.folder(self.b) / "conversations.db"
        self.assertTrue(not b_file.exists() or b"marker alpha" not in b_file.read_bytes())

    # --- caps ----------------------------------------------------------------------

    def test_turns_per_conversation_are_capped_and_oldest_go_first(self):
        cid = self.svc.new_conversation(self.a)["id"]
        for i in range(MAX_TURNS):  # 2 turns per chat, so this goes over the cap
            self.svc.chat(self.a, f"message {i}", cid)
        turns = self.svc.get_conversation(self.a, cid)["turns"]
        self.assertEqual(len(turns), MAX_TURNS)
        self.assertNotEqual(turns[0]["text"], "message 0")  # the oldest went first
        self.assertEqual(turns[-2]["text"], f"message {MAX_TURNS - 1}")

    def test_conversation_count_is_capped(self):
        for _ in range(MAX_CONVERSATIONS):
            self.svc.new_conversation(self.a)
        with self.assertRaises(ApiError) as err:
            self.svc.new_conversation(self.a)
        self.assertEqual(err.exception.status, 409)

    def test_stored_text_is_capped(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "x" * 3000, cid)
        turns = self.svc.get_conversation(self.a, cid)["turns"]
        self.assertTrue(all(len(t["text"]) <= MAX_TEXT for t in turns))

    # --- secrets are not written ----------------------------------------------------

    def test_secrets_are_redacted_before_they_are_stored(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "my password is hunter2 and the key is k_abcdefghijklmnopqrstu", cid)
        stored = " ".join(t["text"] for t in self.svc.get_conversation(self.a, cid)["turns"])
        self.assertNotIn("hunter2", stored)
        self.assertNotIn("k_abcdefghijklmnopqrstu", stored)
        self.assertIn("[redacted]", stored)

    def test_redact_handles_token_shapes_and_pairs(self):
        self.assertEqual(redact("token: t_abcdefghijklmnopqrst"), "token [redacted]")
        self.assertEqual(redact("api key = sk-abcdefghijklmnop"), "api key [redacted]")
        self.assertEqual(redact("plain text stays"), "plain text stays")

    def test_conversation_events_in_the_journal_carry_no_text(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.svc.chat(self.a, "journal marker QQ7", cid)
        self.svc.delete_conversation(self.a, cid)
        journal = (self.folder(self.a) / "journal.jsonl").read_text(encoding="utf-8")
        self.assertIn("conversation_deleted", journal)
        self.assertNotIn("QQ7", journal)

    # --- delete removes it everywhere -----------------------------------------------

    def test_delete_removes_the_turns_and_the_summary_and_the_bytes(self):
        cid = self.svc.new_conversation(self.a)["id"]
        for i in range(12):  # enough text to compact older turns into summary notes
            self.svc.chat(self.a, f"ZZMARKER {i} " + "filler text " * 20, cid)
        self.assertTrue(any(b"ZZMARKER" in p.read_bytes() for p in self.folder(self.a).rglob("*") if p.is_file()))
        self.assertTrue(self.svc.delete_conversation(self.a, cid))
        self.assertIsNone(self.svc.get_conversation(self.a, cid))
        with self.assertRaises(ApiError):
            self.svc.chat(self.a, "still there?", cid)  # no summary survives to answer for it
        for path in self.folder(self.a).rglob("*"):
            if path.is_file():
                self.assertNotIn(b"ZZMARKER", path.read_bytes(), path.name)

    def test_delete_twice_is_404(self):
        cid = self.svc.new_conversation(self.a)["id"]
        self.assertTrue(self.svc.delete_conversation(self.a, cid))
        self.assertFalse(self.svc.delete_conversation(self.a, cid))


if __name__ == "__main__":
    unittest.main()
