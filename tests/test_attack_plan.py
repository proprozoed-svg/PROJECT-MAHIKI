"""One test per fix from the queue attack plan (docs/review/queue_attack_plan.md). Each fails on the
code before its fix. Fake backends and temp folders only; no real desktop, no real app is opened."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import ApiError
from mahiki.background import BackgroundStore
from mahiki.desktop import DesktopTools, FakeBackend
from mahiki.desktop_x11 import SubprocessRunner, X11Backend
from mahiki.journal import Journal, verify
from mahiki.service import Service
from tests.support import decide_task


def _model(system: str, user: str) -> str:
    return ""


class Base(unittest.TestCase):
    backend_factory = FakeBackend

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.backend = self.backend_factory()
        self.svc = Service(self.root, ScriptedModel(_model), desktop_backend=self.backend, desktop_dry_run=False)
        self.alice = self.user("alice")

    def tearDown(self) -> None:
        self.svc.worker.stop()
        self.svc.close()
        self._tmp.cleanup()

    def user(self, name: str):
        return self.svc.users.get(self.svc.create_user(name)["user"]["id"])

    def run_all(self, rounds: int = 20) -> None:
        for _ in range(rounds):
            if not self.svc.worker.run_once():
                return

    def open_task(self, user, name: str = "Calc", dry_run: bool = False):
        return self.svc.create_task(user, {"goal": f"open {name}", "grants": ["app.open"],
                                           "app_scope": [name], "dry_run": dry_run,
                                           "steps": [{"tool": "app.open", "args": {"name": name}}]})


class OnceOnly(Base):
    """Fix 1: one approval opens an app at most once, even if a journal write fails after the open."""

    def test_journal_failure_after_open_does_not_open_twice(self) -> None:
        self.backend.argv = {"Calc": ["/usr/bin/calc"]}
        task = self.open_task(self.alice)
        self.run_all(2)
        self.assertEqual(self.svc.get_task(self.alice, task["id"])["state"], "needs_approval")
        self.assertTrue(decide_task(self.svc, self.alice, task["id"], approve=True))
        real = Journal.append

        def flaky(journal, who, event, **fields):
            if fields.get("decision") == "opened":
                raise OSError("disk full")
            return real(journal, who, event, **fields)

        with mock.patch.object(Journal, "append", flaky):
            self.run_all(10)
        self.assertEqual(self.backend.opened, ["Calc"])
        self.assertEqual(self.svc.get_task(self.alice, task["id"])["state"], "done")


class Isolation(Base):
    """Fix 2: one user's slow step does not hold up another user's task."""

    class SlowBackend(FakeBackend):
        def list_windows(self):
            time.sleep(2.0)
            return ["slow"]

    backend_factory = SlowBackend

    def test_fast_task_is_not_held_behind_a_slow_step(self) -> None:
        mallory = self.user("mallory")
        self.svc.create_task(mallory, {"goal": "slow", "grants": ["screen.list_windows"], "dry_run": False,
                                       "steps": [{"tool": "screen.list_windows"}]})
        fast = self.svc.create_task(self.alice, {"goal": "write", "grants": ["fs.write"], "dry_run": False,
                                                 "steps": [{"tool": "fs.write",
                                                            "args": {"path": "a.txt", "content": "x"}}]})
        started = time.monotonic()
        self.svc.worker.start()
        while self.svc.get_task(self.alice, fast["id"])["state"] != "done" and time.monotonic() - started < 10:
            time.sleep(0.02)
        waited = time.monotonic() - started
        self.assertEqual(self.svc.get_task(self.alice, fast["id"])["state"], "done")
        self.assertLess(waited, 1.5, "alice's task waited behind mallory's slow step")


class LeaseOwner(unittest.TestCase):
    """Fix 3: a worker that lost its lease cannot advance or fail the task."""

    def test_stale_owner_cannot_advance_the_task(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            store = BackgroundStore(Path(d) / "bg.db")
            tid = store.create("alice", {"goal": "g", "steps": [{"tool": "fs.write", "args": {}}] * 2,
                                         "grants": ["fs.write"], "app_scope": [], "dry_run": False,
                                         "max_steps": 5, "max_seconds": 60, "max_retries": 2})
            self.assertTrue(store.mark_running(tid, "process-A"))
            store.clock = lambda: 10**12  # A's lease expires
            store.recover()
            self.assertTrue(store.mark_running(tid, "process-B"))
            store.step_done(tid, 0.1, "fs.write", "a", owner="process-A")
            store.step_error(tid, "boom", 2, 0.1, owner="process-A")
            store.finish(tid, "failed", "stale", owner="process-A")
            row = store._row(tid)
            self.assertEqual((row["state"], row["pos"]), ("running", 0))
            store.close()


class Environment(unittest.TestCase):
    """Fix 5: opened apps get only the allow-listed environment and their own folder, and the kill switch stops them."""

    def test_admin_key_is_not_passed_to_the_app(self) -> None:
        env = {"MAHIKI_ADMIN_KEY": "secret-admin-key", "MAHIKI_KEY": "secret", "DISPLAY": ":0", "PATH": "/usr/bin"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("mahiki.desktop_x11.subprocess.Popen") as popen:
            popen.return_value = mock.Mock()
            SubprocessRunner().spawn(["/usr/bin/calc"])
        kwargs = popen.call_args.kwargs
        self.assertNotIn("MAHIKI_ADMIN_KEY", kwargs["env"])
        self.assertNotIn("MAHIKI_KEY", kwargs["env"])
        self.assertEqual(kwargs["env"].get("DISPLAY"), ":0")

    def test_kill_switch_stops_apps_the_server_opened(self) -> None:
        proc = mock.Mock()
        proc.pid = 4242
        proc.poll.return_value = None
        runner = mock.Mock()
        runner.spawn.return_value = proc
        backend = X11Backend({"Calc": ["/usr/bin/calc"]}, runner=runner, which=lambda n: "/x")
        backend.open_app("Calc")
        with mock.patch("mahiki.desktop_x11.os.killpg") as killpg:
            backend.stop_spawned()
        killpg.assert_called_once()
        self.assertEqual(killpg.call_args.args[0], 4242)

    def test_worker_stops_spawned_apps_while_the_switch_is_on(self) -> None:
        backend = FakeBackend()
        with mock.patch.object(backend, "stop_spawned") as stop:
            with tempfile.TemporaryDirectory() as d:
                svc = Service(d, ScriptedModel(_model), desktop_backend=backend)
                try:
                    svc.kill_set_global(True, "test")
                    svc.worker.run_once()
                finally:
                    svc.close()
        stop.assert_called()


class ApprovalPinsTheAction(Base):
    """Fix 6: the approval shows and pins the resolved command; approvals expire."""

    def test_approval_shows_argv_and_a_changed_command_needs_a_new_approval(self) -> None:
        self.backend.argv = {"Calc": ["/usr/bin/calc"]}
        task = self.open_task(self.alice)
        self.run_all(2)
        pending = self.svc.get_task(self.alice, task["id"])["pending_approval"]
        self.assertIn("/usr/bin/calc", pending["action"])
        self.backend.argv = {"Calc": ["/tmp/other"]}  # the command changed after the owner looked
        decide_task(self.svc, self.alice, task["id"], approve=True)
        self.run_all(5)
        self.assertEqual(self.backend.opened, [])
        self.assertEqual(self.svc.get_task(self.alice, task["id"])["state"], "needs_approval")

    def test_extra_keys_on_app_open_are_refused(self) -> None:
        from mahiki.background import TaskError, validate_new_task
        with self.assertRaises(TaskError):
            validate_new_task({"goal": "g", "grants": ["app.open"], "app_scope": ["Calc"],
                               "steps": [{"tool": "app.open", "args": {"name": "Calc", "argv": ["sh"]}}]})

    def test_unanswered_approval_expires_and_is_journaled(self) -> None:
        task = self.open_task(self.alice)
        self.run_all(2)
        self.svc.background.approval_ttl = -1
        self.svc.worker.run_once()
        self.assertFalse(decide_task(self.svc, self.alice, task["id"], approve=True))
        self.assertEqual(self.svc.get_task(self.alice, task["id"])["state"], "cancelled")
        journal = (self.root / "users" / self.alice.id / "journal.jsonl").read_text(encoding="utf-8")
        self.assertIn('"approval_expired"', journal)
        self.assertEqual(self.backend.opened, [])



class SecondFactor(unittest.TestCase):
    """Fix 41: a token alone cannot approve a tier-3 action; the user's key is needed again."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.svc = Service(Path(self._tmp.name), ScriptedModel(_model), desktop_backend=FakeBackend(),
                           desktop_dry_run=False)
        created = self.svc.create_user("alice")
        self.alice = self.svc.users.get(created["user"]["id"])
        self.key = created["key"]
        self.task = self.svc.create_task(self.alice, {"goal": "rm", "grants": ["fs.delete"], "dry_run": False,
                                                      "steps": [{"tool": "fs.delete", "args": {"path": "x"}}]})
        self.svc.worker.run_once()

    def tearDown(self) -> None:
        self.svc.worker.stop()
        self.svc.close()
        self._tmp.cleanup()

    def test_tier3_approval_without_the_key_is_refused(self) -> None:
        with self.assertRaises(ApiError) as ctx:
            self.svc.decide_task(self.alice, self.task["id"], approve=True)
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(self.svc.get_task(self.alice, self.task["id"])["state"], "needs_approval")

    def test_tier3_approval_with_the_wrong_key_is_refused(self) -> None:
        with self.assertRaises(ApiError):
            self.svc.decide_task(self.alice, self.task["id"], approve=True, key="not-the-key")

    def test_tier3_approval_with_the_key_works(self) -> None:
        self.assertTrue(self.svc.decide_task(self.alice, self.task["id"], approve=True, key=self.key))

    def test_denying_needs_no_key(self) -> None:
        self.assertTrue(self.svc.decide_task(self.alice, self.task["id"], approve=False))


    def test_a_yes_written_into_the_database_is_not_a_yes(self) -> None:
        """Someone who can edit background.db, but not read task.key, cannot approve or relabel an action."""
        import json
        db, tid = self.svc.background.db, self.task["id"]
        pending = json.loads(db.execute("SELECT pending FROM bg_tasks WHERE id = ?", (tid,)).fetchone()[0])
        relabelled = json.dumps({**pending, "action": "fs.read harmless.txt"})
        db.execute("UPDATE bg_tasks SET pending = ? WHERE id = ?", (relabelled, tid))
        with self.assertRaises(ApiError) as ctx:
            self.svc.decide_task(self.alice, tid, approve=True, key=self.key)
        self.assertEqual(ctx.exception.status, 409)
        db.execute("UPDATE bg_tasks SET state = 'queued', approval_state = 'approved', approved_fp = ? WHERE id = ?",
                   (pending["fp"], tid))
        db.commit()
        self.svc.worker.run_once()
        self.assertEqual(self.svc.get_task(self.alice, tid)["state"], "needs_approval")


class KillSwitch(unittest.TestCase):
    """Fixes 7 and 8: turning the switch off is local only, and a create cannot slip in while it turns on."""

    def test_create_cannot_slip_past_a_kill_that_is_turning_on(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bg.db"
            creator = BackgroundStore(path)
            killer = BackgroundStore(path)
            checked = threading.Event()
            real_check = creator.kill_engaged

            def slow_check() -> bool:
                value = real_check()
                checked.set()
                time.sleep(0.3)  # the kill is written during this gap, on another connection
                return value

            creator.kill_engaged = slow_check
            body = {"goal": "g", "steps": [{"tool": "fs.write", "args": {}}], "grants": ["fs.write"],
                    "app_scope": [], "dry_run": False, "max_steps": 5, "max_seconds": 60, "max_retries": 2}
            from mahiki.background import validate_new_task
            fields = validate_new_task({k: v for k, v in body.items() if k not in ("app_scope",)})
            created: list[str] = []
            t = threading.Thread(target=lambda: created.append(creator.create("alice", fields)))
            t.start()
            checked.wait(5)
            killer.set_kill(True, "cli")
            t.join(10)
            self.assertTrue(created)
            self.assertEqual(creator.get("alice", created[0])["state"], "cancelled")
            creator.close()
            killer.close()

    def test_turning_the_switch_off_over_http_is_refused(self) -> None:
        from mahiki.api import ApiError, Handler

        with tempfile.TemporaryDirectory() as d:
            svc = Service(d, ScriptedModel(_model))
            try:
                svc.kill_set_global(True, "test")
                handler = Handler.__new__(Handler)
                with mock.patch.object(Handler, "service", new_callable=mock.PropertyMock, return_value=svc), \
                        mock.patch.object(Handler, "_check_admin_key", return_value=None):
                    with self.assertRaises(ApiError) as ctx:
                        handler._h_kill_put(None, {"engaged": False}, None)
                self.assertEqual(ctx.exception.status, 403)
                self.assertTrue(svc.kill_status()["engaged"])  # still on
            finally:
                svc.close()


class JournalLock(unittest.TestCase):
    """Fix 9: appends from several threads (or processes) keep one chain."""

    def test_concurrent_appends_keep_the_chain(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "journal.jsonl"
            journals = [Journal(path), Journal(path)]

            def write(j: Journal, tag: str) -> None:
                for n in range(40):
                    j.append("alice", "desktop_open", tool="app.open", item=f"{tag}{n}", decision="dry_run")

            threads = [threading.Thread(target=write, args=(journals[i], f"t{i}")) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            ok, count = verify(path)
            self.assertTrue(ok)
            self.assertEqual(count, 80)


if __name__ == "__main__":
    unittest.main()
