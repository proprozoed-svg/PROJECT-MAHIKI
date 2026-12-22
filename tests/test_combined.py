"""Rules that only hold when the backend, queue, egress and backup parts are joined. Each of these was silently
lost, with no merge conflict, when the branches were merged by git alone."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mahiki import journal as journal_module
from mahiki.adapters import ScriptedModel
from mahiki.admin_key import AdminKeys, digest
from mahiki.backup import BackupError, create_backup, load_key, restore_backup
from mahiki.chainlog import verify_log
from mahiki.credit import Credit
from mahiki.dbcheck import PlantedCode
from mahiki.workspace import WorkspaceUnreadable
from mahiki.journal import Journal, JournalError, verify
from mahiki.limits import LimitExceeded, RateLimits
from mahiki.service import ApiError, Service
from tests.support import good_responder

REPO = Path(__file__).resolve().parent.parent


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "data"
        self.key = load_key(None, create=True)
        self.svc = self.open(self.home)
        made = self.svc.create_user("Ann")
        self.ann = self.svc.users.get(made["user"]["id"])
        self.folder = self.svc.workspaces.ensure_folder(self.ann.id)

    def open(self, home: Path) -> Service:
        svc = Service(home, ScriptedModel(good_responder), journal_key=self.key)
        self.addCleanup(svc.close)
        return svc

    def write_task(self, svc=None, path="a.txt") -> str:
        svc = svc or self.svc
        task = svc.create_task(self.ann, {"goal": "w", "grants": ["fs.write"], "dry_run": False, "max_retries": 0,
                                          "steps": [{"tool": "fs.write", "args": {"path": path, "content": "x"}}]})
        for _ in range(3):
            svc.worker.run_once()
        return svc.get_task(self.ann, task["id"])["state"]


class SafetySwitches(Base):
    def test_policy_and_safe_mode_reach_both_chat_and_background(self) -> None:
        (self.folder / "policy.json").write_text(json.dumps({"version": 1, "deny_tools": ["fs.write"]}))
        self.assertEqual(self.write_task(), "failed")
        with self.svc.workspaces.locked(self.ann.id) as ws:
            self.assertIsNotNone(ws.gateway.policy)
            self.assertEqual(ws.gateway.policy.decide("fs.write", 1)[0], "deny")
        (self.folder / "policy.json").unlink()
        self.assertEqual(self.write_task(), "done")
        self.svc.safe_mode_set(True, "owner")
        self.assertEqual(self.write_task(), "queued")
        with self.svc.workspaces.locked(self.ann.id) as ws:
            self.assertEqual(ws.gateway.policy.decide("fs.write", 1)[0], "deny")

    def test_every_command_line_entry_loads(self) -> None:
        env = {**os.environ, "MAHIKI_HOME": str(self.root / "cli")}
        for args in (["--help"], ["health"], ["safe-mode", "on"], ["safe-mode", "status"], ["kill", "status"]):  # health makes the data
            done = subprocess.run([sys.executable, "-m", "mahiki", *args], cwd=REPO, env=env,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, (args, done.stdout, done.stderr))


    def test_a_trigger_planted_in_any_database_is_refused(self) -> None:
        self.assertEqual(self.write_task(), "done")
        Credit(self.folder).topup(100, "start")
        self.svc.new_conversation(self.ann)
        self.svc.close()
        paths = [p for p in self.home.rglob("*.db")]
        self.assertGreaterEqual(len(paths), 6, paths)
        for path in paths:
            with self.subTest(path.name):
                before = path.read_bytes()
                conn = sqlite3.connect(path)
                table = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchone()[0]
                conn.execute(f"CREATE TRIGGER evil AFTER INSERT ON {table} BEGIN SELECT 1; END")
                conn.commit()
                conn.close()
                with self.assertRaises((PlantedCode, WorkspaceUnreadable, LimitExceeded)):
                    svc = self.open(self.home)
                    with svc.workspaces.locked(self.ann.id):  # opens this user's own databases
                        pass
                    Credit(self.folder).view()
                    RateLimits(self.folder).admit("fs.read", 0)
                path.write_bytes(before)

    def test_the_service_itself_asks_for_the_key_before_an_approval(self) -> None:
        for call in (self.svc.decide, self.svc.decide_task):
            with self.assertRaises(ApiError) as ctx:
                call(self.ann, "x", True)
            self.assertIn(ctx.exception.status, (401, 403))


class BackupOfSignedFiles(Base):
    def test_a_backup_taken_during_writes_restores_to_logs_that_still_accept_writes(self) -> None:
        Credit(self.folder).topup(100, "start")
        self.assertEqual(self.write_task(), "done")
        stop = threading.Event()

        def busy() -> None:
            n = 0
            while not stop.is_set():
                n += 1
                Credit(self.folder).topup(100, "more")
                with self.svc.workspaces.locked(self.ann.id) as ws:
                    ws.gateway._audit("t", "fs.read", {}, "allow")
                self.svc.auth_journal.append("server", "busy", count=n)

        writer = threading.Thread(target=busy)
        writer.start()
        try:
            archives = [create_backup(self.home, self.root / f"bk{n}", key=self.key) for n in range(4)]
        finally:
            stop.set()
            writer.join()
        for n, archive in enumerate(archives):
            home = self.root / f"restored{n}"
            restore_backup(archive, home, key=self.key)
            folder = home / "users" / self.ann.id
            self.assertTrue(verify_log(folder / "audit.jsonl")[0])
            self.assertTrue(Credit(folder).view()["chain_ok"])
            Credit(folder).topup(100, "after")
            self.assertEqual(self.write_task(self.open(home), "after.txt"), "done")

    def test_a_users_own_file_with_a_log_name_does_not_stop_backups(self) -> None:
        (self.folder / "sandbox").mkdir(exist_ok=True)
        for name in ("journal.jsonl", "auth.jsonl", "audit.jsonl"):
            (self.folder / "sandbox" / name).write_text("not a log")
        archive = create_backup(self.home, self.root / "bk", key=self.key)
        restore_backup(archive, self.root / "r", key=self.key)
        self.assertEqual((self.root / "r" / "users" / self.ann.id / "sandbox" / "journal.jsonl").read_text(),
                         "not a log")

    def test_a_line_added_by_hand_is_not_backed_up_as_genuine(self) -> None:
        path = self.home / "auth.jsonl"
        last = path.read_text().splitlines()[-1]
        forged = {"seq": json.loads(last)["seq"] + 1, "ts": 1, "who": "x", "event": "forged",
                  "prev": journal_module._digest(last)}
        with path.open("a") as fh:
            fh.write(json.dumps(forged, sort_keys=True) + "\n")
        with self.assertRaises(BackupError):
            create_backup(self.home, self.root / "bk", key=self.key)
        with self.assertRaises(JournalError):  # and the running server does not sign over it
            self.svc.auth_journal.append("server", "next")


class RestoreKeepsRevocations(Base):
    """A backup is a copy of the past. Putting it back must not give access back to anyone."""

    def restored(self, change, home="r", overwrite=False):
        archive = create_backup(self.home, self.root / "bk", key=self.key, clock=lambda: 1_700_000_000.0)
        change()
        notes: list[str] = []
        target = self.home if overwrite else self.root / home
        restore_backup(archive, target, key=self.key, overwrite=overwrite, notes=notes)
        return self.open(target), notes

    def test_disabled_deleted_and_revoked_stay_that_way(self) -> None:
        bob = self.svc.create_user("Bob")
        cat = self.svc.create_user("Cat")
        dan = self.svc.create_user("Dan")
        device = self.svc.add_device("Ann", "phone")

        def change() -> None:
            self.svc.set_user_disabled("Bob", True)
            self.svc.delete_user("Cat", "Cat")
            self.svc.set_user_disabled("Dan", True)
            self.svc.set_user_disabled("Dan", False)
            self.svc.revoke_device(device["device"]["id"])

        svc, notes = self.restored(change)
        for name, made in (("Bob", bob), ("Cat", cat)):
            with self.assertRaises(ApiError):
                svc.login(name, made["key"])
        self.assertTrue(svc.login("Dan", dan["key"])["token"])  # enabled again later: the newest change wins
        self.assertIsNone(svc.devices.for_key(device["key"]))
        self.assertTrue(any("deleted after this backup" in note for note in notes), notes)

    def test_a_retired_admin_key_stays_retired_on_this_server_only(self) -> None:
        old = self.svc.rotate_admin_key()
        new = []
        svc, _ = self.restored(lambda: new.append(self.svc.rotate_admin_key()))
        self.assertEqual(svc.admin_keys.stored_digest(), digest(new[0]))
        self.assertNotEqual(svc.admin_keys.stored_digest(), digest(old))
        other = self.open(self.root / "other")  # another server that shares the key folder
        other.create_user("Eve")
        theirs = other.rotate_admin_key()
        archive = create_backup(self.root / "other", self.root / "bk2", key=self.key, clock=lambda: 1_700_000_000.0)
        self.svc.rotate_admin_key()
        restore_backup(archive, self.root / "r2", key=self.key)
        self.assertEqual(AdminKeys(self.root / "r2").stored_digest(), digest(theirs))

    def test_a_task_active_in_the_backup_does_not_run_again(self) -> None:
        task = self.svc.create_task(self.ann, {
            "goal": "w", "grants": ["fs.write"], "dry_run": False,
            "steps": [{"tool": "fs.write", "args": {"path": "a.txt", "content": "x"}}]})
        svc, notes = self.restored(lambda: self.svc.worker.run_once())
        svc.worker.run_once()
        self.assertEqual(svc.get_task(self.ann, task["id"])["state"], "cancelled")
        self.assertFalse((self.root / "r" / "users" / self.ann.id / "sandbox" / "a.txt").exists())
        self.assertTrue(any("nothing runs twice" in note for note in notes), notes)

    def test_safety_switches_survive_a_restore_in_place(self) -> None:
        def change() -> None:
            self.svc.safe_mode_set(True, "owner")
            self.svc.background.set_kill(True, "owner")
            self.svc.close()

        svc, _ = self.restored(change, overwrite=True)
        self.assertTrue(svc.safe_mode_status()["engaged"])
        self.assertTrue(svc.background.kill_engaged())

    def test_a_change_goes_ahead_when_the_log_cannot_be_written(self) -> None:
        folder = self.root / "keys"
        (folder / "key-resets.log").mkdir(parents=True)  # a folder in its place: every write to it fails
        with mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(folder / "backup.key")}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.svc.set_user_disabled("Ann", True)
        self.assertIn("make the change again", err.getvalue())
        self.assertTrue(self.svc.list_users()[0]["disabled"])


class JournalCrash(unittest.TestCase):
    def test_a_crash_around_a_line_leaves_a_signed_journal_that_opens(self) -> None:
        key = b"k" * 32
        for number, lines in ((1, 1), (2, 2)):  # before the line is written, then after it
            with self.subTest(number=number), tempfile.TemporaryDirectory() as d:
                path = Path(d) / "journal.jsonl"
                Journal(path, key).append("a", "one")
                real, calls = journal_module._write_head, []

                def write(*args, **kw):
                    calls.append(1)
                    if len(calls) == number:
                        raise KeyboardInterrupt
                    real(*args, **kw)

                with mock.patch.object(journal_module, "_write_head", write), self.assertRaises(KeyboardInterrupt):
                    Journal(path, key).append("a", "two")
                self.assertEqual(verify(path, key), (True, lines))
                Journal(path, key).append("a", "three")
                self.assertEqual(verify(path, key), (True, lines + 1))


if __name__ == "__main__":
    unittest.main()
