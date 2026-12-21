"""Round trip: back up a live server's data, restore into an empty folder, start a fresh server on it,
and check memory, conversations, background tasks, the journal and chat all carry over."""
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.backup import create_backup, restore_backup
from mahiki.journal import verify as verify_journal
from mahiki.service import Service
from tests.support import good_responder

from tests.backup_key import KEY, stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()



def _files(raw: bytes) -> dict[str, bytes]:
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist() if "/" in n}


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.original = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        made = self.original.create_user("Asha")
        self.key = made["key"]
        self.user = self.original.users.get(made["user"]["id"])
        self.cid = self.original.new_conversation(self.user)["id"]
        self.original.chat(self.user, "remember the blue door", conversation=self.cid)
        with self.original.workspaces.locked(self.user.id) as ws:
            entry = ws.memory.write("the blue door is in the hall", source="test", author="user")
            ws.memory.accept(entry.id)
        self.original.create_task(self.user, {"goal": "tidy the hall", "grants": ["fs.write"],
                                              "steps": [{"tool": "fs.write", "args": {"path": "h.txt"}}]})
        self.original.logout(self.original.login("Asha", self.key)["token"])

    def tearDown(self):
        self.original.close()
        self.tmp.cleanup()

    def test_restored_server_matches_the_original(self):
        before = _files(self.original.export_user(self.user, self.key)[0])
        archive = create_backup(self.home, self.root / "bk")
        fresh_home = self.root / "fresh"
        fresh_home.mkdir()  # an empty data folder, as on a new machine
        restore_backup(archive, fresh_home)

        fresh = Service(fresh_home, ScriptedModel(good_responder), journal_key=KEY)
        try:
            session = fresh.login("Asha", self.key)  # the old key works on the restored server
            user = fresh.users.get(session["user"]["id"])
            after = _files(fresh.export_user(user, self.key)[0])

            self.assertEqual(json.loads(after["memory.json"]), json.loads(before["memory.json"]))
            self.assertEqual(json.loads(after["conversations.json"]), json.loads(before["conversations.json"]))
            self.assertEqual(json.loads(after["background_tasks.json"]),
                             json.loads(before["background_tasks.json"]))
            self.assertEqual(json.loads(after["tasks.json"]), json.loads(before["tasks.json"]))
            old_lines = before["journal.jsonl"].splitlines()
            self.assertEqual(after["journal.jsonl"].splitlines()[: len(old_lines)], old_lines)  # same lines, same order

            # Chat continues the restored conversation: the old turns are read back, new ones are added.
            conv = fresh.get_conversation(user, self.cid)
            self.assertEqual(len(conv["turns"]), 2)
            fresh.chat(user, "what colour is the door?", conversation=self.cid)
            conv = fresh.get_conversation(user, self.cid)
            self.assertEqual(len(conv["turns"]), 4)
            self.assertIn("remember the blue door", conv["turns"][0]["text"])

            # The restored journal chain still verifies and keeps counting from where it stopped.
            ok, count = verify_journal(fresh_home / "users" / user.id / "journal.jsonl")
            self.assertTrue(ok)
            self.assertGreater(count, 0)
            self.assertEqual(len(fresh.background.list(user.id)), 1)
        finally:
            fresh.close()


if __name__ == "__main__":
    unittest.main()
