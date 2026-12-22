"""Journal heads signed with the server key (n11b): a rewritten or unsigned head is refused."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from mahiki import logregister
from mahiki.journal import Journal, JournalError, head_path, verify

KEY = bytes(range(32))
OTHER = bytes(range(1, 33))


class SignedHeadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "auth.jsonl"
        j = Journal(self.path, KEY)
        for i in range(3):
            j.append("u", "login_ok", reason=str(i))

    def test_head_carries_a_mac_and_verify_with_the_key_passes(self):
        self.assertIn("mac", json.loads(head_path(self.path).read_text()))
        self.assertEqual(verify(self.path, KEY), (True, 3))

    def test_a_rewritten_head_is_refused_on_open(self):
        lines = self.path.read_text().splitlines(True)[:2]
        self.path.write_text("".join(lines))
        last = lines[-1].rstrip("\n")
        head_path(self.path).write_text(json.dumps(
            {"seq": 2, "hash": hashlib.sha256(last.encode()).hexdigest()}))  # unsigned, recomputed
        with self.assertRaises(JournalError):
            Journal(self.path, KEY)
        self.assertEqual(verify(self.path, KEY)[0], False)

    def test_a_head_signed_by_another_key_is_refused(self):
        with self.assertRaises(JournalError):
            Journal(self.path, OTHER)

    def test_a_journal_from_before_heads_is_signed_only_when_the_owner_says_so(self):
        head_path(self.path).unlink()
        logregister.forget(self.path)  # written before logs were recorded in the key folder
        for given in ({}, {"adopt": True}):
            with self.assertRaises(JournalError):
                Journal(self.path, KEY, **given)
        Journal(self.path, KEY, adopt_headless=True)
        Journal(self.path, KEY).append("a", "two")
        self.assertTrue(verify(self.path, KEY)[0])

    def test_an_unsigned_head_is_refused_until_sign_journals_adopts_it(self):
        h = json.loads(head_path(self.path).read_text())
        head_path(self.path).write_text(json.dumps({"seq": h["seq"], "hash": h["hash"]}))  # pre-signing head
        logregister.forget(self.path)
        with self.assertRaises(JournalError):
            Journal(self.path, KEY)
        Journal(self.path, KEY, adopt=True)  # what sign-journals does, only where the chain matches
        self.assertIn("mac", json.loads(head_path(self.path).read_text()))
        self.assertEqual(verify(self.path, KEY), (True, 3))

    def test_an_unsigned_head_on_a_log_that_was_signed_before_is_never_adopted(self):
        h = json.loads(head_path(self.path).read_text())
        head_path(self.path).write_text(json.dumps({"seq": h["seq"], "hash": h["hash"]}))
        with self.assertRaises(JournalError):
            Journal(self.path, KEY, adopt=True)
        head_path(self.path).unlink()
        with self.assertRaises(JournalError):
            Journal(self.path, KEY, adopt_headless=True)

    def test_an_unsigned_head_fails_verify_with_a_key(self):
        h = json.loads(head_path(self.path).read_text())
        head_path(self.path).write_text(json.dumps({"seq": h["seq"], "hash": h["hash"]}))
        self.assertEqual(verify(self.path, KEY)[0], False)
        self.assertEqual(verify(self.path)[0], True)  # no key: the chain check, as before

    def test_a_journal_with_lines_but_no_head_is_refused_with_a_key(self):
        head_path(self.path).unlink()
        with self.assertRaises(JournalError):
            Journal(self.path, KEY)


if __name__ == "__main__":
    unittest.main()
