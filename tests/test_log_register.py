"""Logs are also recorded in the key folder, so deleting or swapping a log together with its head shows."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki import logregister
from mahiki.adapters import ScriptedModel
from mahiki.backup import BackupError, create_backup, load_key, restore_backup
from mahiki.chainlog import ChainBroken, ChainLog, verify_log
from mahiki.credit import Credit, CreditError
from mahiki.journal import Journal, JournalError, head_path, verify
from mahiki.payments import FakeGateway
from mahiki.recovery import quarantine_logs
from mahiki.service import Service
from tests.support import good_responder

KEY = bytes(range(32))


class RegisterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "auth.jsonl"

    def journal(self, path=None, lines=3):
        journal = Journal(path or self.path, KEY)
        for n in range(lines):
            journal.append("u", "login_ok", reason=str(n))
        return journal

    def test_a_journal_deleted_with_its_head_is_refused_while_running_and_after_a_restart(self):
        journal = self.journal()
        self.path.unlink()
        head_path(self.path).unlink()
        self.assertFalse(verify(self.path, KEY)[0])
        with self.assertRaises(JournalError):
            journal.append("u", "login_ok")
        with self.assertRaisesRegex(JournalError, "this server wrote 3"):
            Journal(self.path, KEY)

    def test_an_older_pair_put_back_is_refused(self):
        journal = self.journal()
        old = self.path.read_bytes(), head_path(self.path).read_bytes()
        journal.append("u", "approval_used")
        self.path.write_bytes(old[0])
        head_path(self.path).write_bytes(old[1])
        self.assertFalse(verify(self.path, KEY)[0])
        with self.assertRaises(JournalError):
            Journal(self.path, KEY)

    def test_another_users_longer_log_in_its_place_is_refused(self):
        mine, other = self.root / "a" / "journal.jsonl", self.root / "b" / "journal.jsonl"
        self.journal(mine, 2)
        self.journal(other, 5)
        shutil.copy(other, mine)
        shutil.copy(head_path(other), head_path(mine))
        self.assertFalse(verify(mine, KEY)[0])
        with self.assertRaises(JournalError):
            Journal(mine, KEY)

    def test_an_audit_log_deleted_with_its_head_is_refused(self):
        log = ChainLog(self.root / "audit.jsonl")
        for n in range(2):
            log.append({"n": n})
        log.path.unlink()
        head_path(log.path).unlink()
        self.assertFalse(verify_log(log.path)[0])
        with self.assertRaises(ChainBroken):
            log.append({"n": 3})

    def test_a_deleted_ledger_is_refused_and_not_started_again_at_zero(self):
        credit = Credit(self.root, gateway=FakeGateway(), synchronous="OFF")
        credit.topup(500)
        for path in self.root.glob("credit*"):
            path.unlink()
        fresh = Credit(self.root, gateway=FakeGateway(), synchronous="OFF")
        self.assertFalse(fresh.audit()["ok"])
        with self.assertRaises(CreditError):
            fresh.topup(1)
        fresh.adopt_head()  # the owner accepts the loss
        fresh.topup(1)

    def test_a_crash_before_the_record_is_written_locks_nobody_out(self):
        journal = self.journal()
        with mock.patch.object(logregister, "record", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            journal.append("u", "login_ok")
        self.assertEqual(verify(self.path, KEY), (True, 4))
        Journal(self.path, KEY).append("u", "login_ok")
        self.assertEqual(logregister.recorded(self.path)[0], 5)

    def test_an_edited_record_is_not_trusted(self):
        self.journal()
        file = logregister._file(logregister.normal(self.path))
        file.write_text(file.read_text().replace('"seq": 3', '"seq": 0'))
        with self.assertRaises(JournalError):
            Journal(self.path, KEY)

    def test_a_folder_that_cannot_be_written_is_named(self):
        (self.root / "file").write_text("x")
        with mock.patch.dict(os.environ, {logregister.ENV: str(self.root / "file" / "sub")}), \
                self.assertRaisesRegex(JournalError, logregister.ENV):
            Journal(self.path, KEY)


class ServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.key = self.root / "home", load_key(None, create=True)
        svc = self.open()
        self.user = svc.create_user("Ana")["user"]["id"]
        Journal(self.home / "users" / self.user / "journal.jsonl", self.key).append(self.user, "chat")
        svc.close()

    def open(self):
        return Service(self.home, ScriptedModel(good_responder), journal_key=self.key)

    def test_recovery_after_a_whole_user_folder_and_the_login_log_were_deleted(self):
        shutil.rmtree(self.home / "users" / self.user)
        for path in (self.home / "auth.jsonl", head_path(self.home / "auth.jsonl")):
            path.unlink()
        with self.assertRaises(JournalError):
            self.open()
        with self.assertRaises(BackupError):
            create_backup(self.home, self.root / "backups", key=self.key)
        report = quarantine_logs(self.home, self.key, "test")
        self.assertEqual({d["file"]: d["deleted_lines"] for d in report["details"]},
                         {"auth": 2, f"{self.user} journal": 1})
        self.assertIn("the log was deleted", (self.home / "auth.jsonl").read_text())
        self.open().close()
        self.assertEqual(quarantine_logs(self.home, self.key, "test")["details"], [])

    def test_a_restore_of_shorter_logs_is_accepted_and_recorded(self):
        archive = create_backup(self.home, self.root / "backups", key=self.key)
        lines = logregister.recorded(self.home / "auth.jsonl")[0]
        svc = self.open()
        svc.create_user("Ben")
        svc.close()
        restore_backup(archive, self.home, overwrite=True, key=self.key)
        self.assertEqual(logregister.recorded(self.home / "auth.jsonl")[0], lines)
        self.open().close()

    def test_deleting_an_account_is_not_a_missing_log(self):
        svc = self.open()
        svc.delete_user("Ana", "Ana")
        self.assertEqual(logregister.missing(self.home), {})
        svc.close()

    def test_logs_from_before_the_register_are_recorded_when_the_server_starts(self):
        path = self.home / "users" / self.user / "journal.jsonl"
        logregister.forget(path)
        self.open().close()
        self.assertEqual(logregister.recorded(path)[0], 1)


if __name__ == "__main__":
    unittest.main()
