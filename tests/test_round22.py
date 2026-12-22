"""Round 22 of the attack run: a fact deleted from the chat, and a database file that cannot be opened."""
import contextlib
import io
import json
import unittest
from unittest import mock

from mahiki.journal import Journal, JournalError
from mahiki.workspace import WorkspaceUnreadable
from tests.test_round12 import ServerCase as _ServerCase


class ForgetFromTheChat(_ServerCase):
    def setUp(self):
        super().setUp()
        self.svc.chat(self.user, "remember Bruno is our dog")

    def lines(self):
        path = self.home / "users" / self.user.id / "journal.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_no_line_no_delete(self):
        with mock.patch.object(Journal, "append", side_effect=JournalError("disk full")):
            with self.assertRaises(JournalError):
                self.svc.chat(self.user, "forget #1")
        self.assertEqual([f["id"] for f in self.svc.facts(self.user)], [1])

    def test_both_lines_name_the_fact(self):
        self.assertEqual(self.svc.chat(self.user, "forget #1")["state"], "done")
        self.assertEqual(self.svc.facts(self.user), [])
        named = [(r["event"], r.get("item")) for r in self.lines() if r["event"].startswith("memory_forg")]
        self.assertEqual(named, [("memory_forget_started", 1), ("memory_forgotten", 1)])

    def test_a_failed_closing_line_does_not_hide_the_delete(self):
        real = Journal.append

        def fails_after(journal, who, event, **fields):
            if event != "memory_forget_started":
                raise JournalError("disk full")
            return real(journal, who, event, **fields)

        with mock.patch.object(Journal, "append", fails_after), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.svc.chat(self.user, "forget #1")["state"], "done")
        self.assertEqual(self.svc.facts(self.user), [])

    def test_an_unknown_number_leaves_no_line(self):
        self.assertEqual(self.svc.chat(self.user, "forget #77")["state"], "rejected")
        self.assertFalse([r for r in self.lines() if r["event"].startswith("memory_forg")])


class UnreadableFile(_ServerCase):
    def test_each_damaged_file_is_named_and_others_go_on(self):
        ben = self.svc.find_user(self.svc.create_user("Ben")["user"]["name"])
        self.svc.close()
        folder = self.home / "users" / self.user.id
        for name in ("memory.db", "conversations.db", "tasks.db"):
            kept = (folder / name).read_bytes()
            (folder / name).write_bytes(b"not a database" * 200)
            svc = self.open()
            with self.subTest(name), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(WorkspaceUnreadable, name):
                    svc.chat(self.user, "hello")
                self.assertTrue(svc.chat(ben, "remember I like tea")["text"])
                svc._closing_for(self.user.id, "tasks_stopped", count=0)  # needs only the log, so it still works
            svc.close()
            (folder / name).write_bytes(kept)


if __name__ == "__main__":
    unittest.main()
