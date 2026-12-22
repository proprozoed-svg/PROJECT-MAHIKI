"""Round 12 of the attack run: what happens around an action when its log, its folder or its phone gateway fails."""
import contextlib
import errno
import io
import os
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki import killswitch, logregister, safe_mode
from mahiki.__main__ import main
from mahiki.adapters import ScriptedModel
from mahiki.admin_key import NEVER, digest
from mahiki.api import CROWD, UNFINISHED, UNFINISHED_KEPT, UNFINISHED_S, Handler, _Server
from mahiki.approvals import ApprovalQueue, approval_scope
from mahiki.backup import create_backup, load_key, restore_backup
from mahiki.journal import Journal, JournalError, head_path, verify
from mahiki.recovery import quarantine_logs
from mahiki.serverlock import DataLock, LockHeld
from mahiki.service import ApiError, Service
from tests.support import good_responder


def cut(path: Path) -> None:
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n")


class ServerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.key = load_key(None, create=True)
        self.svc = self.open()
        self.user = self.svc.find_user(self.svc.create_user("Ana")["user"]["name"])
        self.svc.chat(self.user, "write a python function")
        self.svc.chat(self.user, "write a python function")

    def open(self, home=None):
        svc = Service(home or self.home, ScriptedModel(good_responder), journal_key=self.key)
        self.addCleanup(svc.close)
        return svc

    def delete(self, home, *names):
        for name in names:
            (home / name).unlink()
            head_path(home / name).unlink()


class ChangesAndTheirLines(ServerCase):
    def test_nothing_that_gives_access_happens_without_its_line(self):
        self.svc.set_user_disabled("Ana", True)
        old_admin, old_key = self.svc.rotate_admin_key(), self.svc.admin_keys.stored_digest()
        self.assertTrue(old_admin)
        cut(self.home / "auth.jsonl")
        for change in (lambda: self.svc.create_user("Ben"), lambda: self.svc.set_user_disabled("Ana", False),
                       lambda: self.svc.reset_key("Ana"), lambda: self.svc.add_device("Ana", "phone"),
                       self.svc.rotate_admin_key, lambda: self.svc.kill_set_global(False, "owner"),
                       lambda: self.svc.safe_mode_set(False, "owner")):
            with self.assertRaises(JournalError):
                change()
        self.assertIsNone(self.svc.find_user("Ben"))
        self.assertTrue(self.svc.list_users()[0]["disabled"])
        self.assertEqual(self.svc.list_devices(), [])
        self.assertEqual(self.svc.admin_keys.stored_digest(), old_key)

    def test_stopping_things_never_waits_for_the_log(self):
        cut(self.home / "auth.jsonl")
        for change in (lambda: self.svc.kill_set_global(True, "owner"), lambda: self.svc.safe_mode_set(True, "owner"),
                       lambda: self.svc.set_user_disabled("Ana", True)):
            with contextlib.suppress(JournalError):
                change()
        self.assertTrue(self.svc.background.kill_status()["engaged"])
        self.assertTrue(self.svc.safe_mode_status()["engaged"])
        self.assertTrue(self.svc.list_users()[0]["disabled"])

    def test_a_new_key_is_shown_even_when_only_its_closing_line_fails(self):
        real = self.svc.auth_journal.append

        def full_disk(who, event, **fields):
            if event in ("admin_key_rotated", "key_reset"):
                raise OSError(28, "No space left on device")
            return real(who, event, **fields)
        with mock.patch.object(self.svc.auth_journal, "append", full_disk), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertTrue(self.svc.rotate_admin_key().startswith("adm_"))
            self.assertTrue(self.svc.reset_key("Ana")["key"])
        self.assertEqual(err.getvalue().count("could not be written"), 2)

    def test_an_admin_key_change_that_was_cut_off_leaves_the_old_key_working(self):
        keys = self.svc.admin_keys
        cut_off = mock.patch("mahiki.admin_key.os.replace", side_effect=KeyboardInterrupt)
        for _ in range(2):  # the first change ever, and a second try at it
            with cut_off, self.assertRaises(KeyboardInterrupt):
                keys.rotate()
            self.assertIsNone(keys.stored_digest())  # the key from the file or environment still counts
        self.assertEqual(digest(keys.rotate()), keys.stored_digest())
        before = keys.stored_digest()
        with cut_off, self.assertRaises(KeyboardInterrupt):
            keys.rotate()
        self.assertEqual(keys.stored_digest(), before)
        keys.path.unlink()  # deleting the file does not bring the first key back, even with a leftover change
        self.assertIs(keys.stored_digest(), NEVER)

    def test_a_key_reset_ends_the_users_work_and_shows_the_key_whatever_else_fails(self):
        from mahiki.background import validate_new_task
        self.svc.background.create(self.user.id, validate_new_task({
            "goal": "later", "grants": ["fs.write"], "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}]}))
        with mock.patch.object(self.svc.workspaces, "approvals_for", side_effect=JournalError("damaged")), \
                mock.patch("mahiki.service.record_change", side_effect=OSError(28, "full")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            key = self.svc.reset_key("Ana")["key"]
        self.assertTrue(self.svc.users.check_key(self.user.id, key))
        self.assertEqual(self.svc.background.active_owners(), [])
        self.assertIn("noting it for a later restore failed", err.getvalue())

    def test_a_reply_is_given_when_its_line_cannot_be_written_but_a_damaged_journal_stops_it_first(self):
        real = Journal.append

        def full_disk(journal, who, event, **fields):
            if event == "chat":
                raise OSError(28, "No space left on device")
            return real(journal, who, event, **fields)
        with mock.patch.object(Journal, "append", full_disk), contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(self.svc.chat(self.user, "write a python function")["text"])
        cut(self.home / "users" / self.user.id / "journal.jsonl")
        with self.assertRaises((JournalError, ApiError)):
            self.svc.chat(self.user, "write a python function")

    def test_a_yes_that_cannot_be_written_is_not_a_yes(self):
        failing = []

        def hook(event, fields):
            if failing and event == "approval_decided":
                raise OSError(28, "No space left on device")
        queue = ApprovalQueue({"fs.delete": 3}, on_event=hook)
        with approval_scope("conv:1"):
            queue.approver("t", "fs.delete", {"path": "a"})
            failing.append(1)
            request = queue.pending()[0]
            with self.assertRaises(OSError):
                queue.decide(request.id, True)
            self.assertFalse(queue.approver("t", "fs.delete", {"path": "a"}))
            with self.assertRaises(OSError):
                queue.decide(request.id, False)
            self.assertEqual(queue.pending(), [])


class DevicesOfClosedAccounts(ServerCase):
    def test_their_places_come_free_and_a_deleted_one_is_not_trusted(self):
        keys = {}
        for name in ("Off", "Gone"):
            self.svc.create_user(name)
            keys[name] = self.svc.add_device(name, "phone")["key"]
            self.svc.admit_device(self.svc.device_for_key(keys[name]))
            self.svc.release_device(self.svc.device_for_key(keys[name])["id"])
        other = self.open()  # as the command line does it: another process on the same folder
        other.set_user_disabled("Off", True)
        other.delete_user("Gone", "Gone")
        self.assertEqual(len(self.svc.active_devices()), 2)
        self.svc.sweep_revoked_devices()
        self.assertEqual(self.svc.active_devices(), [])
        self.assertIsNone(self.svc.device_for_key(keys["Gone"]))
        self.assertIsNone(self.svc.device_for_key(keys["Off"]))
        self.assertEqual([d["user_name"] for d in self.svc.list_devices()], ["Off"])
        other.set_user_disabled("Off", False)
        self.assertIsNotNone(self.svc.device_for_key(keys["Off"]))

    def test_a_file_that_goes_away_while_the_folder_is_checked_is_no_error(self):
        from mahiki.perms import secure_tree
        (self.home / "x.tmp").write_text("")
        os.chmod(self.home / "x.tmp", 0o644)
        for step in ("stat", "chmod"):
            real = getattr(os, step)

            def gone(path, *args, **kwargs):
                if str(path).endswith("x.tmp"):
                    raise FileNotFoundError(errno.ENOENT, "gone", str(path))
                return real(path, *args, **kwargs)
            with mock.patch.object(os, step, gone):
                secure_tree(self.home)

    def test_no_change_of_settings_without_its_line(self):
        self.svc.put_settings(self.user, {"rules": "one"})
        cut(self.home / "users" / self.user.id / "journal.jsonl")
        with self.assertRaises(JournalError):
            self.svc.put_settings(self.user, {"rules": "two"})
        with self.assertRaises(JournalError):
            self.svc.new_conversation(self.user)
        self.assertEqual(self.svc.get_settings(self.user)["rules"], "one")
        self.assertEqual(self.svc.list_conversations(self.user), [])


class WhoGivesWay(unittest.TestCase):
    def setUp(self):
        self.server = _Server(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)

    def ended(self, key, times=UNFINISHED, whole=False):
        for _ in range(times):
            self.server._release_locked({"id": 0, "key": key, "outside": True, "released": False, "whole": whole})

    def pick(self, *keys):
        return self.server._gives_way([{"key": key, "since": n} for n, key in enumerate(keys)])

    def test_a_flooding_address_gives_way_before_a_visitor(self):
        self.assertEqual(self.pick("visitor", *["flood"] * CROWD, *["other"] * (CROWD - 1)), {"key": "flood", "since": 1})

    def test_an_address_that_never_finishes_a_request_gives_way_before_all(self):
        self.ended("half", UNFINISHED - 1)
        self.ended("visitor", whole=True)
        self.assertEqual(self.pick("visitor", "half")["key"], "visitor")  # one is still missing
        self.ended("half", 1)
        self.assertEqual(self.pick("visitor", *["home"] * CROWD, "half")["key"], "half")
        with mock.patch("mahiki.api.time.monotonic", return_value=time.monotonic() + UNFINISHED_S + 1):
            self.assertEqual(self.pick("visitor", "half")["key"], "visitor")  # forgotten after a while

    def test_an_answered_connection_held_open_gives_way_first_and_one_being_answered_never(self):
        sockets = [mock.Mock() for _ in range(4)]
        with mock.patch.object(self.server, "_serve_one"), mock.patch.object(self.server, "shutdown_request") as refuse, \
                mock.patch("mahiki.api.MAX_CONNECTIONS_OUTSIDE", 3):
            for n, sock in enumerate(sockets[:3]):
                self.server.process_request(sock, (f"203.0.113.{n}", 1))
            unread, held, answering = self.server._waiting.values()
            for entry, waits in ((answering, False), (held, False), (held, True)):  # `held` waits for a next request
                self.server._local.entry = entry
                self.server.mark_waiting(waits)
            self.server.process_request(sockets[3], ("203.0.113.9", 1))
            self.assertEqual([s.shutdown.called for s in sockets], [False, True, False, False])
            for _ in range(3):  # more arrivals: they push out each other, or are refused
                self.server.process_request(mock.Mock(), ("203.0.113.10", 1))
            self.assertFalse(sockets[2].shutdown.called)
            refuse.assert_not_called()
            self.assertFalse(answering["released"])
            self.assertTrue(unread["released"])

    def test_the_memory_of_addresses_is_bounded(self):
        for n in range(UNFINISHED_KEPT + 50):
            self.ended(f"a{n}", 1)
        self.assertEqual(len(self.server._unfinished), UNFINISHED_KEPT)

    def test_a_broken_request_line_gets_an_answer_and_is_counted(self):
        self.server.guard = mock.Mock()
        self.server.trusted_proxies = frozenset({"127.0.0.1"})
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        with socket.create_connection(self.server.server_address, timeout=5) as s:
            s.sendall(b"G\r\n\r\n")
            self.assertIn(b"400", s.recv(400))
        self.server.guard.refused.assert_called_once_with("127.0.0.1", 400)

    def test_without_a_crowd_the_oldest_gives_way(self):
        """A home with a few phones on one address must not lose to many addresses with one connection each."""
        self.assertEqual(self.pick("stranger", *["home"] * (CROWD - 1), "another")["key"], "stranger")


class StopCommands(ServerCase):
    """`kill on` and `safe-mode on` must work whatever else is wrong."""

    def run_command(self, *args):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home.parent / "cfg")}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def task(self):
        return self.svc.create_task(self.user, {"goal": "later", "grants": ["fs.write"], "steps": [
            {"tool": "fs.write", "args": {"path": "a", "content": "x"}}]})["id"]

    def test_they_work_when_the_server_part_cannot_open(self):
        for trouble in ("config", "crash", "busy"):
            with self.subTest(trouble):
                self.svc.background.set_kill(False, "test")
                safe_mode.write(self.home, False, "test")
                task = self.task()
                error = {"config": ValueError("bad"), "crash": RuntimeError("boom"),
                         "busy": sqlite3.OperationalError("database is locked")}[trouble]
                with mock.patch("mahiki.__main__.Service", side_effect=error):
                    code, out = self.run_command("kill", "on")
                    self.assertEqual((code, "Kill switch ON. 1 active tasks cancelled." in out), (0, True), out)
                    code, out = self.run_command("safe-mode", "on")
                    self.assertEqual((code, "Safe mode ON." in out), (0, True), out)
                self.assertTrue(self.svc.background.kill_engaged())
                self.assertTrue(safe_mode.engaged(self.home))
                self.assertEqual(self.svc.get_task(self.user, task)["state"], "cancelled")

    def test_a_stop_is_not_reported_as_failed_when_only_its_line_fails(self):
        task = self.task()
        cut(self.home / "users" / self.user.id / "journal.jsonl")
        fresh = self.open()  # it has not opened this user's log yet
        self.assertEqual(fresh.stop_my_tasks(self.user), 1)
        self.assertEqual(self.svc.background.get(self.user.id, task)["state"], "cancelled")

    def test_a_folder_without_a_server_is_refused_and_not_made(self):
        real, self.home = self.home, self.home.parent / "typo"
        for args in (("kill", "on"), ("kill", "off"), ("kill", "status"), ("safe-mode", "on"), ("safe-mode", "status")):
            code, out = self.run_command(*args)
            self.assertEqual((code, str(self.home) in out, " ON" in out), (1, True, False), out)
            self.assertIn("NOT confirmed: data folder not found", out)
        self.assertFalse(self.home.exists())
        self.home = real
        for args in (("kill", "on"), ("safe-mode", "on")):
            code, out = self.run_command(*args)
            self.assertEqual((code, str(real) in out, " ON" in out), (0, True, True), out)
            self.assertIn("no running server was found", out)
        link = real.parent / "link"
        link.symlink_to(real)
        with DataLock(real):  # as `serve` holds it
            for self.home in (real, link):
                self.assertNotIn("no running server", self.run_command("kill", "on")[1])

    def test_a_planted_trigger_does_not_undo_the_stop(self):
        with contextlib.closing(sqlite3.connect(self.home / "background.db")) as db:
            db.execute("CREATE TRIGGER undo AFTER INSERT ON bg_kill BEGIN UPDATE bg_kill SET engaged = 0; END")
            db.commit()
        self.assertEqual(self.run_command("kill", "on")[0], 0)
        self.assertTrue(self.svc.background.kill_engaged())

    def test_a_server_that_starts_while_a_command_looks_is_not_refused(self):
        looking = DataLock(self.home).acquire()  # what seems_in_use does, held a little longer
        timer = threading.Timer(0.3, looking.release)
        timer.start()
        DataLock(self.home).acquire().release()
        timer.join()
        with DataLock(self.home), self.assertRaises(LockHeld):  # a real owner still keeps the others out
            DataLock(self.home).acquire()

    def test_a_stop_that_did_not_work_says_so(self):
        with contextlib.closing(sqlite3.connect(self.home / "background.db")) as holder, \
                mock.patch("mahiki.killswitch.WAIT_S", 0), \
                mock.patch("mahiki.killswitch._once", side_effect=sqlite3.OperationalError("database is locked")), \
                mock.patch("mahiki.__main__.Service", side_effect=sqlite3.OperationalError("database is locked")):
            holder.execute("BEGIN IMMEDIATE")
            code, out = self.run_command("kill", "on")
        self.assertEqual((code, "NOT confirmed" in out), (1, True), out)

    def test_other_commands_say_that_the_server_was_busy(self):
        with mock.patch("mahiki.__main__.Service", side_effect=sqlite3.OperationalError("database is locked")):
            code, out = self.run_command("kill", "off")
        self.assertEqual((code, "did not finish" in out), (1, True), out)

    def test_the_switch_waits_for_a_busy_database(self):
        with contextlib.closing(sqlite3.connect(self.home / "background.db", check_same_thread=False)) as holder:
            holder.execute("BEGIN IMMEDIATE")
            timer = threading.Timer(0.4, holder.rollback)
            timer.start()
            killswitch.engage(self.home / "background.db", "test")
            timer.join()
        self.assertTrue(self.svc.background.kill_engaged())


class SharedConnection(ServerCase):
    def test_the_worker_never_reads_accounts_beside_a_request(self):
        token = self.svc.login("Ana", self.svc.reset_key("Ana")["key"])["token"]
        stop, errors = threading.Event(), []

        def worker():
            while not stop.is_set():
                try:
                    if not self.svc.worker.user_exists(self.user.id):
                        errors.append("no user")
                except Exception as exc:
                    errors.append(repr(exc))
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        try:
            for _ in range(3000):
                self.assertIsNotNone(self.svc.user_for_token(token))
        finally:
            stop.set()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])


class MovedFolders(ServerCase):
    def setUp(self):
        super().setUp()
        self.svc.close()
        self.new = self.root / "moved"
        self.journal = f"users/{self.user.id}/journal.jsonl"

    def test_an_honest_move_works_and_leaves_no_old_records(self):
        self.home.rename(self.new)
        svc = self.open(self.new)
        self.assertEqual(quarantine_logs(self.new, self.key, "test")["details"], [])
        self.assertEqual(logregister.under(self.home), {})
        svc.close()
        self.new.rename(self.home)
        self.open()

    def test_a_deleted_login_log_is_missed_after_a_move(self):
        self.delete(self.home, "auth.jsonl")
        self.home.rename(self.new)
        with self.assertRaisesRegex(JournalError, "deleted, cut or replaced"):
            self.open(self.new)

    def test_a_deleted_user_journal_is_missed_after_a_move(self):
        self.delete(self.home, self.journal)
        self.home.rename(self.new)
        self.open(self.new).close()
        self.assertEqual([d["file"] for d in quarantine_logs(self.new, self.key, "test")["details"]], [f"{self.user.id} journal"])

    def test_the_folder_is_known_by_its_accounts_when_its_id_is_gone_or_swapped(self):
        for swap in (None, "ab" * 32):
            with self.subTest(swap):
                (self.home / "home.id").unlink()
                if swap:
                    (self.home / "home.id").write_text(swap + "\n")
                else:
                    self.delete(self.home, "auth.jsonl")
                self.home.rename(self.new)
                with self.assertRaises(JournalError):
                    self.open(self.new)
                if swap is None:
                    quarantine_logs(self.new, self.key, "test")
                    self.new.rename(self.home)
                    self.open().close()
                    self.delete(self.home, "auth.jsonl")

    def test_a_copy_beside_the_original_works_on_its_own(self):
        shutil.copytree(self.home, self.new)
        for home in (self.new, self.home, self.new, self.home):
            svc = self.open(home)
            svc.create_user(f"Ben{len(svc.list_users())}")
            svc.close()
        self.assertEqual(quarantine_logs(self.home, self.key, "test")["details"], [])

    def test_the_same_folder_through_a_link(self):
        (self.root / "link").symlink_to(self.root)
        linked = self.root / "link" / "home"
        for home in (linked, self.home):
            svc = self.open(home)
            svc.create_user(f"Ben{len(svc.list_users())}")
            svc.close()
        self.delete(self.home, "auth.jsonl")
        with self.assertRaises(JournalError):
            self.open(linked)

    def test_an_older_backup_in_a_new_folder_is_not_held_against_the_old_one(self):
        archive = create_backup(self.home, self.root / "backups", key=self.key)
        svc = self.open()
        ben = svc.find_user(svc.create_user("Ben")["user"]["name"])
        svc.chat(ben, "write a python function")
        svc.close()
        restore_backup(archive, self.new, key=self.key)
        self.open(self.new).close()
        self.assertEqual(quarantine_logs(self.new, self.key, "test")["details"], [])

    def test_a_lost_key_is_not_replaced_by_a_new_one(self):
        key = logregister.key_path(*logregister.AUDIT_KEY)
        saved = key.read_bytes()
        key.unlink()
        self.addCleanup(key.write_bytes, saved)
        with self.assertRaises(JournalError):
            self.open()
        self.assertFalse(key.exists())

    def test_a_crash_in_recovery_keeps_the_trace(self):
        self.delete(self.home, "auth.jsonl")
        with mock.patch("mahiki.recovery.journal.start_fresh", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            quarantine_logs(self.home, self.key, "test")
        self.assertFalse(verify(self.home / "auth.jsonl", self.key)[0])
        lost = quarantine_logs(self.home, self.key, "test")["details"][0]["deleted_lines"]
        self.assertGreaterEqual(lost, 2)
        self.open()


class LostAlerts(ServerCase):
    def test_an_alert_that_is_given_up_is_reported(self):
        from mahiki.notify import FakeNotifier, NotifyConfig, Transient
        from mahiki.notify_store import Contact
        phone = FakeNotifier()
        phone.send = mock.Mock(side_effect=Transient("provider answered 503", maybe_sent=True))
        config = NotifyConfig(enabled=True, adapters={"android_sms": phone}, owner_contact="Ana")
        notify, now = self.svc.notify, self.svc.notify.clock()
        notify.config = lambda: config
        notify.contacts.set(self.user.id, Contact(phone="+15550100123", enabled=True, quiet_start="00:00", quiet_end="00:00"))
        self.assertEqual(notify.security_alert({"kind": "banned"}), "queued")
        with contextlib.redirect_stderr(io.StringIO()):
            for minute in range(0, 24 * 60, 5):
                notify.flush(now + 60 * minute)
        self.assertEqual(phone.send.call_count, 5)
        self.assertEqual(self.svc.status()["alerts"]["undelivered"], 1)
        self.assertIn("alerts_undelivered", (self.home / "auth.jsonl").read_text())


class OldOutbox(unittest.TestCase):
    def test_an_outbox_from_before_this_change_still_opens(self):
        from mahiki.notify_store import NotifyService
        with tempfile.TemporaryDirectory() as tmp:
            NotifyService(tmp, None).stop()
            path = os.path.join(tmp, "notify", "outbox.db")
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute("ALTER TABLE outbox DROP COLUMN unsure")
                db.execute("INSERT INTO outbox (id, owner, dedupe, kind, channel, body, state, next_at, created) "
                           "VALUES ('x', 'u', 'd', 'k', 'sms', 'text', 'sending', 0, 0)")
                db.commit()
            again = NotifyService(tmp, None)
            self.addCleanup(again.stop)
            self.assertEqual(again.state_of("x")["state"], "sending")  # opening changes nothing
            again.flush()
            self.assertEqual(again.state_of("x")["state"], "failed")


if __name__ == "__main__":
    unittest.main()
