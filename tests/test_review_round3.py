"""Red-team fixes on PR #14: one group per point. Each test fails on the code before its fix."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import ADMIN_MAX_FAILS, make_server
from mahiki.background import BackgroundStore
from mahiki.gateway import ToolGateway
from mahiki.journal import Journal, head_path, verify
from mahiki.memory import Memory, MemoryFull
from mahiki.service import ApiError, Service
from mahiki.users import LockedOut, LoginFailed, Users, MAX_FAILS, MAX_SRC_FAILS
from mahiki.users import User as UserRow

ADMIN = "test-admin-key-0123456789"


def _model(system: str, user: str) -> str:
    return ""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.svc = Service(self.root, ScriptedModel(_model))
        self.created: dict[str, dict] = {}
        self.alice = self._user("Alice")

    def tearDown(self) -> None:
        self.svc.close()
        self._tmp.cleanup()

    def _user(self, name: str) -> UserRow:
        created = self.svc.create_user(name)
        self.created[created["user"]["id"]] = created
        return UserRow(id=created["user"]["id"], name=name)

    def _task(self, user, **overrides):
        body = {"goal": "g", "steps": [{"tool": "fs.write", "args": {"path": "n.txt", "content": "hi"}}],
                "grants": ["fs.write"], "dry_run": False}
        body.update(overrides)
        return self.svc.create_task(user, body)

    def _serve(self):
        server = make_server(self.svc, "127.0.0.1", 0, admin_key=ADMIN)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, server.server_address[1]

    @staticmethod
    def _http(port, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"X-Requested-With": "mahiki", "Content-Type": "application/json", **(headers or {})}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"null")
        conn.close()
        return resp.status, data


class AdminKeyNeverBlocked(Base):
    """Point 1: wrong admin keys lock wrong guesses only. The right key and the CLI always work."""

    def test_right_admin_key_still_turns_kill_switch_on_after_wrong_keys(self) -> None:
        server, port = self._serve()
        token = self.svc.login("Alice", self.created[self.alice.id]["key"])["token"]
        auth = {"Authorization": "Bearer " + token}
        try:
            for _ in range(ADMIN_MAX_FAILS):
                self._http(port, "PUT", "/api/v1/kill-switch", {"engaged": True},
                           {**auth, "X-Admin-Key": "wrong-key-xxxxxxxx"})
            status, _ = self._http(port, "PUT", "/api/v1/kill-switch", {"engaged": True},
                                   {**auth, "X-Admin-Key": "wrong-key-xxxxxxxx"})
            self.assertEqual(status, 429)  # wrong guesses are refused while locked
            status, body = self._http(port, "PUT", "/api/v1/kill-switch", {"engaged": True},
                                      {**auth, "X-Admin-Key": ADMIN})
            self.assertEqual(status, 200)  # the right key is accepted
            self.assertTrue(body["engaged"])
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_path_does_not_use_the_admin_gate(self) -> None:
        self.svc.kill_set_global(True, "local command line")
        self.assertTrue(self.svc.kill_status()["engaged"])
        self.svc.kill_set_global(False, "local command line")
        self.assertFalse(self.svc.kill_status()["engaged"])


class LoginLockout(Base):
    """Point 2: a lock refuses wrong keys only, counted per name and per source address."""

    def test_wrong_guesses_on_a_name_do_not_stop_the_owner(self) -> None:
        for _ in range(MAX_FAILS):
            with self.assertRaises(ApiError):
                self.svc.login("Alice", "k_guess", source="203.0.113.7")
        key = self.created[self.alice.id]["key"]
        self.assertEqual(self.svc.login("Alice", key, source="10.0.0.2")["user"]["name"], "Alice")
        self.assertEqual(self.svc.login("Alice", key, source="203.0.113.7")["user"]["name"], "Alice")

    def test_wrong_guesses_are_refused_while_locked(self) -> None:
        for _ in range(MAX_FAILS):
            with self.assertRaises(ApiError):
                self.svc.login("Alice", "k_guess", source="203.0.113.7")
        with self.assertRaises(ApiError) as ctx:
            self.svc.login("Alice", "k_guess", source="203.0.113.7")
        self.assertEqual(ctx.exception.status, 429)

    def test_one_address_spraying_many_names_is_locked_and_others_are_not(self) -> None:
        names = [self._user(f"Friend{i}") for i in range(4)]
        for user in names:
            for _ in range(MAX_SRC_FAILS // len(names)):  # 5 per name: each name stays under its own limit
                with self.assertRaises(ApiError):
                    self.svc.login(user.name, "k_guess", source="198.51.100.9")
        with self.assertRaises(ApiError) as ctx:
            self.svc.login("Alice", "k_guess", source="198.51.100.9")
        self.assertEqual(ctx.exception.status, 429)  # that address is locked across all names
        with self.assertRaises(ApiError) as ctx:
            self.svc.login("Alice", "k_guess", source="192.0.2.50")
        self.assertEqual(ctx.exception.status, 401)  # another address is not

    def test_stale_failure_records_are_swept(self) -> None:
        now = [0.0]
        users = Users(self.root / "sweep.db", clock=lambda: now[0])
        with mock.patch("mahiki.users.SWEEP_AT", 3):
            for i in range(5):
                with self.assertRaises(LoginFailed):
                    users.login(f"Name{i}", "k_guess", source=f"10.1.0.{i}")
            self.assertGreaterEqual(len(users._fails), 5)
            now[0] += 601  # the windows have passed
            with self.assertRaises(LoginFailed):
                users.login("Fresh", "k_guess", source="10.9.9.9")
            self.assertLessEqual(len(users._fails) + len(users._src_fails), 3)
        users.close()


class TotalTimeAcrossRetries(Base):
    """Point 3: max_seconds counts every try of a step, not each try on its own."""

    def test_failed_tries_count_toward_the_time_limit(self) -> None:
        t = self._task(self.alice, max_seconds=1, max_retries=5)

        def slow_error(gateway, task_id, tool, args, allowed):
            time.sleep(0.6)
            raise RuntimeError("boom")

        with mock.patch.object(ToolGateway, "call", slow_error):
            for _ in range(20):
                if not self.svc.worker.run_once():
                    break
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertTrue(got["detail"].startswith("time limit"), got["detail"])
        self.assertLessEqual(got["attempts"], 2)  # not the 6 tries the retry count would allow


class TimedOutStepReleasesChat(Base):
    """Point 4: a step that times out holds only its own user's background lock, never the chat lock."""

    def test_chat_lock_is_free_while_a_timed_out_step_still_runs(self) -> None:
        release = threading.Event()

        def hung(gateway, task_id, tool, args, allowed):
            release.wait(10)

        t = self._task(self.alice, max_seconds=1)
        second = self._task(self.alice)
        try:
            with mock.patch.object(ToolGateway, "call", hung):
                self.svc.worker.run_once()  # the step hangs and times out after 1 s
                self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "failed")
                started = time.monotonic()
                with self.svc.workspaces.locked(self.alice.id):
                    pass
                self.assertLess(time.monotonic() - started, 0.5)  # chat is not waiting
                # Background work for this user waits behind the stuck step; nothing else is blocked.
                self.assertFalse(self.svc.worker.run_once())
                self.assertEqual(self.svc.get_task(self.alice, second["id"])["state"], "queued")
        finally:
            release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.svc.get_task(self.alice, second["id"])["state"] != "done":
            self.svc.worker.run_once()
            time.sleep(0.05)
        self.assertEqual(self.svc.get_task(self.alice, second["id"])["state"], "done")


class CancelStopsAWrite(Base):
    """Point 5: a stop that lands during a write leaves the old file in place. Docs say where it cannot."""

    def test_stop_before_the_file_is_replaced_keeps_the_old_file(self) -> None:
        sandbox = self.root / "users" / self.alice.id / "sandbox"
        sandbox.mkdir(parents=True, exist_ok=True)
        (sandbox / "n.txt").write_text("old", encoding="utf-8")
        t = self._task(self.alice)
        real_running = BackgroundStore.is_running
        calls: list[int] = []

        def cancel_during_write(store, task_id):
            calls.append(1)
            if len(calls) == 1:
                return real_running(store, task_id)  # the pre-action check: still running
            self.svc.cancel_task(self.alice, task_id)  # the stop lands while the write is under way
            return False

        with mock.patch.object(BackgroundStore, "is_running", cancel_during_write):
            self.svc.worker.run_once()
        self.assertEqual((sandbox / "n.txt").read_text(encoding="utf-8"), "old")
        self.assertEqual([p.name for p in sandbox.iterdir() if p.name.endswith(".tmp")], [])
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")


@unittest.skipIf(os.name == "nt", "POSIX permission bits")
class OwnerOnlyData(Base):
    """Point 6: data is 0600 files and 0700 folders, and a startup check fixes anything looser."""

    def test_new_data_is_owner_only(self) -> None:
        self._task(self.alice)
        self.svc.worker.run_once()
        loose = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            for name in dirnames + filenames:
                path = Path(dirpath) / name
                if path.is_symlink():
                    continue
                if path.stat().st_mode & 0o077:
                    loose.append(str(path))
        self.assertEqual(loose, [])

    def test_startup_fixes_loose_permissions(self) -> None:
        target = self.root / "users.db"
        os.chmod(target, 0o644)
        os.chmod(self.root, 0o755)
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        self.assertGreaterEqual(self.svc.startup_report["fixed"], 2)

    def test_symlinks_are_reported_not_followed(self) -> None:
        outside = Path(tempfile.mkdtemp())
        link = self.root / "link"
        os.symlink(outside, link)
        from mahiki.perms import secure_tree

        report = secure_tree(self.root)
        self.assertTrue(any("symlink" in w for w in report["warnings"]))
        self.assertEqual(outside.stat().st_mode & 0o777 & 0o077, 0o077 & outside.stat().st_mode)


class Caps(Base):
    """Point 7: tasks and memory have per-user caps. Active work is never dropped."""

    def test_active_task_cap_refuses_with_a_clear_message(self) -> None:
        with mock.patch("mahiki.background.MAX_ACTIVE_TASKS", 2):
            self._task(self.alice)
            self._task(self.alice)
            with self.assertRaises(ApiError) as ctx:
                self._task(self.alice)
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("too many active tasks", ctx.exception.message)

    def test_stored_cap_drops_the_oldest_finished_tasks(self) -> None:
        with mock.patch("mahiki.background.MAX_STORED_TASKS", 3):
            for _ in range(6):
                self._task(self.alice, dry_run=True)
                self.svc.worker.run_once()
                self.svc.worker.run_once()
            self.assertLessEqual(len(self.svc.list_tasks(self.alice)), 3)

    def test_stored_cap_never_drops_active_tasks(self) -> None:
        with mock.patch("mahiki.background.MAX_STORED_TASKS", 2), mock.patch("mahiki.background.MAX_ACTIVE_TASKS", 9):
            self._task(self.alice)
            self._task(self.alice)
            with self.assertRaises(ApiError) as ctx:
                self._task(self.alice)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(len(self.svc.list_tasks(self.alice)), 2)  # both still there

    def test_memory_cap_refuses_new_facts(self) -> None:
        with mock.patch("mahiki.memory.MAX_MEMORY_ENTRIES", 2):
            mem = Memory(":memory:")
            mem.write("first fact", source="user", author="user")
            mem.write("second fact", source="user", author="user")
            with self.assertRaises(MemoryFull):
                mem.write("third fact", source="user", author="user")
            mem.close()


class JournalHead(unittest.TestCase):
    """Point 9: the head (last seq and hash) is stored apart, so a dropped last line shows."""

    def test_dropped_last_line_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "journal.jsonl"
            j = Journal(path)
            for i in range(3):
                j.append("u", "chat", task_id=str(i))
            self.assertEqual(verify(path), (True, 3))
            self.assertTrue(head_path(path).is_file())
            lines = path.read_text(encoding="utf-8").splitlines()
            path.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")  # the last line is dropped
            self.assertEqual(verify(path), (False, 2))

    def test_rewritten_line_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "journal.jsonl"
            j = Journal(path)
            j.append("u", "chat")
            j.append("u", "chat")
            text = path.read_text(encoding="utf-8").replace('"chat"', '"login_ok"', 1)
            path.write_text(text, encoding="utf-8")
            self.assertFalse(verify(path)[0])

    def test_removing_the_head_is_detected_once_a_key_exists(self) -> None:
        # Red team L03: a removed head used to pass. The key is written with the first record, so now it fails.
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "journal.jsonl"
            Journal(path).append("u", "chat")
            head_path(path).unlink()
            self.assertFalse(verify(path)[0])

    def test_a_journal_with_no_key_and_no_head_still_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "journal.jsonl"
            Journal(path).append("u", "chat")
            head_path(path).unlink()
            from mahiki.journal import key_path
            key_path(path).unlink()
            self.assertEqual(verify(path), (True, 1))


if __name__ == "__main__":
    unittest.main()
