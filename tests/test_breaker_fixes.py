"""Regression tests for the backend breaker's findings (docs/review/backend_break_report.md).

The full red-team probes are in tests/redteam_backend (run them with run.py). These are the fast,
in-process checks for the same fixes.
"""
import os
import stat
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.admin_key import NEVER, AdminKeys, read_admin_key_file
from mahiki.api import ADMIN_GLOBAL_MAX_FAILS, AdminGate
from mahiki.approvals import ApprovalQueue
from mahiki.perms import check_home
from mahiki.service import ApiError, Service
from mahiki.users import MAX_SESSIONS_PER_USER, UserError, name_key, normalize_name
from tests.support import good_responder


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class SessionsAndNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.alice = self.svc.create_user("Alice")
        self.bob = self.svc.create_user("Bob")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_one_users_logins_never_end_another_users_session(self):  # A03
        alice_token = self.svc.login("Alice", self.alice["key"])["token"]
        for _ in range(MAX_SESSIONS_PER_USER + 5):
            self.svc.login("Bob", self.bob["key"])
        self.assertIsNotNone(self.svc.user_for_token(alice_token))

    def test_a_user_keeps_at_most_the_cap_of_sessions(self):  # A03
        tokens = [self.svc.login("Bob", self.bob["key"])["token"] for _ in range(MAX_SESSIONS_PER_USER + 3)]
        live = [t for t in tokens if self.svc.user_for_token(t) is not None]
        self.assertEqual(len(live), MAX_SESSIONS_PER_USER)
        self.assertIsNotNone(self.svc.user_for_token(tokens[-1]))  # the newest survives

    def test_a_chat_approval_unused_in_time_expires(self):  # X4
        clock = Clock()
        q = ApprovalQueue({"fs.delete": 3}, clock=clock, ttl=60)
        self.assertFalse(q.approver("t1", "fs.delete", {"path": "a.txt"}))
        (req,) = q.pending()
        q.decide(req.id, True)
        clock.t += 61
        self.assertFalse(q.approver("t1", "fs.delete", {"path": "a.txt"}))  # spent for good, not reserved

    def test_names_fold_case_and_accents_and_refuse_look_alikes(self):  # A04
        self.assertEqual(name_key(normalize_name("Álice")), name_key(normalize_name("alice")))
        self.assertEqual(name_key(normalize_name("Ａlice")), "alice")  # full-width folds to ASCII
        with self.assertRaises(UserError):
            normalize_name("Аlice")  # Cyrillic A
        with self.assertRaises(UserError):
            normalize_name("Alice\u200b")  # zero-width space

    def test_an_admin_forwarded_address_gets_no_new_budget_and_a_flood_is_capped(self):  # A06
        clock = Clock()
        gate = AdminGate(clock=clock)
        for i in range(ADMIN_GLOBAL_MAX_FAILS):
            gate.failed(f"10.0.{i}.1")  # many addresses, one each
        self.assertTrue(gate.locked("10.9.9.9"))  # a brand-new address is still refused


class AdminKeyHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_deleting_admin_json_after_a_rotation_does_not_revive_the_old_key(self):  # A10
        keys = AdminKeys(self.root)
        keys.rotate()
        (self.root / "admin.json").unlink()
        self.assertIs(keys.stored_digest(), NEVER)

    def test_an_undecodable_admin_json_fails_closed(self):  # A11
        (self.root / "admin.json").write_bytes(b"\xff\xfe\x00 not json")
        self.assertIs(AdminKeys(self.root).stored_digest(), NEVER)

    @unittest.skipIf(os.name == "nt", "FIFOs are a POSIX thing")
    def test_a_fifo_key_file_is_refused_without_hanging(self):  # A09
        fifo = self.root / "admin.key"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(ValueError):
            read_admin_key_file(fifo)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_symlinked_key_file_is_refused(self):  # A09
        target = self.root / "real.key"
        target.write_text("adm_" + "x" * 30 + "\n")
        os.chmod(target, 0o600)
        link = self.root / "admin.key"
        os.symlink(target, link)
        with self.assertRaises(ValueError):
            read_admin_key_file(link)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_data_folder_that_is_a_symlink_is_refused(self):  # A35
        real = self.root / "real"
        real.mkdir()
        link = self.root / "link"
        os.symlink(real, link)
        with self.assertRaises(ValueError):
            check_home(link)

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_a_world_writable_data_folder_is_refused(self):  # A35
        home = self.root / "home"
        home.mkdir()
        os.chmod(home, 0o777)
        with self.assertRaises(ValueError):
            check_home(home)


if __name__ == "__main__":
    unittest.main()


UID = "ab" * 16  # ids are 32 hex characters


class DeletedUserStaysGone(unittest.TestCase):  # M8
    def test_after_forget_nothing_for_that_user_is_served_or_recreated(self):
        from mahiki.workspace import UserGone, Workspaces
        with tempfile.TemporaryDirectory() as d:
            ws = Workspaces(Path(d) / "users", models=None)
            ws.ensure_folder(UID)
            ws.forget(UID)
            with self.assertRaises(UserGone):
                ws.journal_for(UID)
            with self.assertRaises(UserGone):
                ws.approvals_for(UID)
            with self.assertRaises(UserGone):
                ws.file_lock(UID)
            with self.assertRaises(UserGone):
                ws.ensure_folder(UID)
