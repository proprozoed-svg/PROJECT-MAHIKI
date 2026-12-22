"""Background task queue: one test group per rule in mahiki/background.py.

The worker is driven step by step with run_once(), so each test is deterministic.
One test starts the real worker thread to prove the kill switch stops it within seconds.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.background import BackgroundStore, TaskError, validate_new_task
from mahiki.gateway import ToolGateway
from mahiki.service import ApiError, Service
from mahiki.users import User
from tests.support import device_headers
from tests.support import decide_task

def _model(system: str, user: str) -> str:
    return ""


ADMIN_KEY = "test-admin-key-0123456789"


class _HttpMixin:  # HTTP helpers for Base: real server on a random port, real login
    def _serve(self, user: User | None = None, server=None):
        user = user or self.alice
        if server is None:
            server = make_server(self.svc, "127.0.0.1", 0, admin_key=ADMIN_KEY)
            import threading
            threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        session = self.svc.login(user.name, self._key_for(user))
        return server, port, session["token"]

    def _key_for(self, user: User) -> str:
        # Each test user is created with a known key so HTTP login works.
        return self._keys[user.id]

    def _http(self, port: int, method: str, path: str, token: str | None, body: dict | None = None,
              admin: str | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
        req.add_header("Host", "127.0.0.1")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Requested-With", "mahiki")
        for key, value in device_headers(self.svc, path, body, token).items():
            req.add_header(key, value)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if admin:
            req.add_header("X-Admin-Key", admin)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")


class Base(_HttpMixin, unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()  # a temporary home: nothing touches ~/.mahiki
        self.root = Path(self._tmp.name)
        self.svc = Service(self.root, ScriptedModel(_model))
        self._keys: dict[str, str] = {}
        self.alice = self._user("Alice")
        self.bob = self._user("Bob")

    def tearDown(self) -> None:
        self.svc.close()
        self._tmp.cleanup()

    def _user(self, name: str) -> User:
        created = self.svc.create_user(name)
        self._keys[created["user"]["id"]] = created["key"]
        return User(id=created["user"]["id"], name=name)

    def sandbox(self, user: User) -> Path:
        return self.root / "users" / user.id / "sandbox"

    def run_all(self, svc: Service | None = None) -> None:
        svc = svc or self.svc
        for _ in range(200):  # enough for every test; a stuck queue fails the test below
            if not svc.worker.run_once():
                return
        self.fail("worker did not go idle")

    def task(self, user: User, **overrides) -> dict:
        body = {
            "goal": "write a note",
            "steps": [{"tool": "fs.write", "args": {"path": "note.txt", "content": "hi"}}],
            "grants": ["fs.write"],
            "dry_run": False,
        }
        body.update(overrides)
        return self.svc.create_task(user, body)

    def _crash_running(self, task_id: str, lease_until: float = 0.0) -> None:
        """Leave a task as a dead process would: running, with a lease that is over (or still held)."""
        db = sqlite3.connect(str(self.root / "background.db"))
        db.execute("UPDATE bg_tasks SET state = 'running', in_flight = 1, lease_owner = 'dead-process',"
                   " lease_until = ? WHERE id = ?", (lease_until, task_id))
        db.commit()
        db.close()


class DryRunDoesNothing(Base):
    def test_dry_run_logs_and_writes_no_file(self) -> None:
        t = self.task(self.alice, dry_run=True)
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "done")
        self.assertFalse((self.sandbox(self.alice) / "note.txt").exists())
        events = [e["event"] for e in got["log"]]
        self.assertIn("dry_run", events)
        self.assertNotIn("step_started", events)

    def test_dry_run_is_the_default(self) -> None:
        clean = validate_new_task({"goal": "x", "steps": [{"tool": "fs.write", "args": {}}],
                                   "grants": ["fs.write"]})
        self.assertTrue(clean["dry_run"])


class CannotWidenGrants(Base):
    def test_step_outside_grants_is_refused_at_creation(self) -> None:
        with self.assertRaises(ApiError) as ctx:
            self.task(self.alice, steps=[{"tool": "fs.delete", "args": {"path": "a"}}], grants=["fs.write"])
        self.assertEqual(ctx.exception.status, 400)

    def test_grants_changed_in_the_database_are_still_enforced(self) -> None:
        # Even if someone edits the row directly, the worker checks the step against the grants it reads.
        t = self.task(self.alice)
        db = sqlite3.connect(str(self.root / "background.db"))
        db.execute("UPDATE bg_tasks SET steps = ? WHERE id = ?",
                   (json.dumps([{"tool": "fs.delete", "args": {"path": "x"}}]), t["id"]))
        db.commit()
        db.close()
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("changed outside the server", got["detail"])  # the signed row no longer matches

    def test_no_method_changes_grants(self) -> None:
        self.assertFalse(any("grant" in n and n.startswith(("update", "set", "widen", "add"))
                             for n in dir(BackgroundStore)))

    def test_http_has_no_route_that_edits_a_task(self) -> None:
        server, port, token = self._serve()
        try:
            t = self.task(self.alice)
            status, _ = self._http(port, "PUT", f"/api/v1/tasks/{t['id']}", token, {"grants": ["fs.delete"]})
            self.assertEqual(status, 405)
            status, _ = self._http(port, "PATCH", f"/api/v1/tasks/{t['id']}", token, {"grants": ["fs.delete"]})
            self.assertEqual(status, 405)
        finally:
            server.shutdown()
            server.server_close()


class ApprovalForTierThree(Base):
    def _delete_task(self, user: User) -> tuple[dict, Path]:
        target = self.sandbox(user) / "old.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old", encoding="utf-8")
        t = self.task(user, steps=[{"tool": "fs.delete", "args": {"path": "old.txt"}}], grants=["fs.delete"])
        return t, target

    def test_tier_three_waits_and_shows_the_exact_action(self) -> None:
        t, target = self._delete_task(self.alice)
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "needs_approval")
        self.assertEqual(got["pending_approval"]["tool"], "fs.delete")
        self.assertEqual(got["pending_approval"]["action"], 'fs.delete {"path": "old.txt"}')
        self.assertTrue(target.exists())  # nothing ran while waiting

    def test_deny_cancels_and_keeps_the_file(self) -> None:
        t, target = self._delete_task(self.alice)
        self.run_all()
        self.assertTrue(decide_task(self.svc, self.alice, t["id"], approve=False))
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "cancelled")
        self.assertTrue(target.exists())

    def test_approval_runs_the_action_once(self) -> None:
        t, target = self._delete_task(self.alice)
        self.run_all()
        decide_task(self.svc, self.alice, t["id"], approve=True)
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "done")
        self.assertFalse(target.exists())
        self.assertEqual(self.svc.background.get(self.alice.id, t["id"])["attempts"], 0)
        db = sqlite3.connect(str(self.root / "background.db"))
        approval = db.execute("SELECT approval_state, approved_fp FROM bg_tasks WHERE id = ?", (t["id"],)).fetchone()
        db.close()
        self.assertEqual(approval, ("none", None))  # spent

    def test_approval_is_not_reused_for_a_second_run(self) -> None:
        t, target = self._delete_task(self.alice)
        self.run_all()
        decide_task(self.svc, self.alice, t["id"], approve=True)
        self.run_all()
        again = self.task(self.alice, steps=[{"tool": "fs.delete", "args": {"path": "old.txt"}}],
                          grants=["fs.delete"])
        target.write_text("again", encoding="utf-8")
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, again["id"])["state"], "needs_approval")
        self.assertTrue(target.exists())

    def test_approval_is_one_exact_action(self) -> None:
        t, _ = self._delete_task(self.alice)
        self.run_all()
        db = sqlite3.connect(str(self.root / "background.db"))
        # Changing the stored step after approval must not let a different action run.
        decide_task(self.svc, self.alice, t["id"], approve=True)
        db.execute("UPDATE bg_tasks SET steps = ? WHERE id = ?",
                   (json.dumps([{"tool": "fs.delete", "args": {"path": "other.txt"}}]), t["id"]))
        db.commit()
        db.close()
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        # A row edited after approval is refused (its signature no longer matches), so nothing runs.
        self.assertEqual(got["state"], "failed")
        self.assertIn("changed outside the server", got["detail"])


class KillSwitch(Base):
    def test_engaging_cancels_active_tasks_and_blocks_new_ones(self) -> None:
        waiting = self.task(self.alice, steps=[{"tool": "fs.delete", "args": {"path": "x"}}],
                            grants=["fs.delete"])
        self.run_all()  # waiting goes to needs_approval and stops there
        queued = self.task(self.alice)  # created after the run, so it is still queued when the switch is thrown
        status = self.svc.kill_set_global(True, 'test')
        self.assertTrue(status["engaged"])
        self.assertEqual(self.svc.get_task(self.alice, queued["id"])["state"], "cancelled")
        self.assertEqual(self.svc.get_task(self.alice, waiting["id"])["state"], "cancelled")
        with self.assertRaises(ApiError) as ctx:
            self.task(self.alice)
        self.assertEqual(ctx.exception.status, 409)

    def test_worker_runs_nothing_while_engaged(self) -> None:
        self.task(self.alice, dry_run=True)
        self.svc.kill_set_global(True, 'test')
        self.assertFalse(self.svc.worker.run_once())

    def test_global_switch_over_http_needs_the_admin_key(self) -> None:
        server, port, token = self._serve()
        try:
            t = self.task(self.alice)
            status, _ = self._http(port, "PUT", "/api/v1/kill-switch", token, {"engaged": True})
            self.assertEqual(status, 403)  # a signed-in user alone cannot stop everyone
            self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "queued")
            req_status, body = self._http(port, "PUT", "/api/v1/kill-switch", token, {"engaged": True},
                                          admin=ADMIN_KEY)
            self.assertEqual(req_status, 200)
            self.assertTrue(body["engaged"])
            self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")
        finally:
            server.shutdown()
            server.server_close()

    def test_user_stop_over_http_touches_only_the_caller(self) -> None:
        server, port, token_a = self._serve(self.alice)
        _, _, token_b = self._serve(self.bob, server=server)
        try:
            mine = self.task(self.alice)
            theirs = self.task(self.bob)
            status, body = self._http(port, "POST", "/api/v1/tasks/stop", token_a, {})
            self.assertEqual(status, 200)
            self.assertEqual(body["stopped"], 1)
            self.assertEqual(self.svc.get_task(self.alice, mine["id"])["state"], "cancelled")
            self.assertEqual(self.svc.get_task(self.bob, theirs["id"])["state"], "queued")
            self.assertFalse(self.svc.kill_status()["engaged"])  # a user stop is not the global switch
        finally:
            server.shutdown()
            server.server_close()

    def test_switch_survives_restart(self) -> None:
        self.svc.kill_set_global(True, 'test')
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.assertTrue(self.svc.kill_status()["engaged"])
        self.assertFalse(self.svc.worker.run_once())

    def test_running_worker_thread_stops_within_seconds(self) -> None:
        def states():
            return {t["id"]: t["state"] for t in self.svc.list_tasks(self.alice)}
        for _ in range(8):
            self.task(self.alice, dry_run=True)
        self.svc.worker.start()
        try:
            self.svc.kill_set_global(True, 'test')
            stopped = states()  # a task can finish in the moment before the switch; every other one is cancelled by now
            self.assertLessEqual(set(stopped.values()), {"cancelled", "done"})
            self.assertIn("cancelled", stopped.values())
            time.sleep(0.5)  # and a step that was still running changes nothing afterwards
            self.assertEqual(states(), stopped)
        finally:
            self.svc.worker.stop()
        self.assertFalse(self.svc.worker.run_once())

    def test_local_release_allows_new_tasks(self) -> None:
        self.svc.kill_set_global(True, 'test')
        self.svc.kill_set_global(False, 'test')
        self.assertFalse(self.svc.kill_status()["engaged"])
        t = self.task(self.alice, dry_run=True)
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")


class RestartRecovery(Base):
    def test_queued_task_survives_restart_and_runs(self) -> None:
        t = self.task(self.alice)
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "queued")
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")
        self.assertEqual((self.sandbox(self.alice) / "note.txt").read_text(encoding="utf-8"), "hi")

    def test_running_task_goes_back_to_queued_with_one_attempt_used(self) -> None:
        t = self.task(self.alice, max_retries=2)
        self._crash_running(t["id"])
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.svc.worker.recover()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "queued")
        self.assertEqual(got["attempts"], 1)
        self.assertIn("step_retry", [e["event"] for e in got["log"]])

    def test_running_task_with_no_retries_left_fails(self) -> None:
        t = self.task(self.alice, max_retries=0)
        self._crash_running(t["id"])
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.svc.worker.recover()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "failed")

    def test_pending_approval_survives_restart(self) -> None:
        target = self.sandbox(self.alice) / "old.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old", encoding="utf-8")
        t = self.task(self.alice, steps=[{"tool": "fs.delete", "args": {"path": "old.txt"}}], grants=["fs.delete"])
        self.run_all()
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "needs_approval")
        self.assertIsNotNone(got["pending_approval"])


class Limits(Base):
    def test_step_limit(self) -> None:
        steps = [{"tool": "fs.write", "args": {"path": f"f{i}.txt", "content": "x"}} for i in range(3)]
        t = self.task(self.alice, steps=steps, max_steps=3)
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")
        with self.assertRaises(ApiError):
            self.task(self.alice, steps=steps, max_steps=2)  # plan longer than max_steps is refused

    def test_time_limit_between_steps(self) -> None:
        steps = [{"tool": "fs.write", "args": {"path": f"f{i}.txt", "content": "x"}} for i in range(2)]
        t = self.task(self.alice, steps=steps, max_seconds=1)
        real_call = ToolGateway.call

        def slow_call(gateway, task_id, tool, args, allowed):
            time.sleep(0.6)
            return real_call(gateway, task_id, tool, args, allowed)

        with mock.patch.object(ToolGateway, "call", slow_call):
            self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertTrue(got["detail"].startswith("time limit"))
        self.assertLessEqual(got["steps_done"], 1)

    def test_time_limit_stops_a_running_step(self) -> None:
        t = self.task(self.alice, max_seconds=1, max_retries=2)

        release, returned = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hung_call(gateway, task_id, tool, args, allowed):
            release.wait(60)  # far longer than the whole time limit
            returned.set()

        with mock.patch.object(ToolGateway, "call", hung_call):
            started = time.monotonic()
            self.run_all()
            elapsed = time.monotonic() - started
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("time limit reached during a step", got["detail"])
        self.assertNotIn("step_retry", [e["event"] for e in got["log"]])  # a timed-out step is not retried
        self.assertFalse(returned.is_set())  # the worker moved on at the limit, not when the step returned
        self.assertLess(elapsed, 20)  # the limit is 1 s; the rest is room for a slow disk

    def test_retries_per_step_then_fail(self) -> None:
        t = self.task(self.alice, max_retries=2)
        with mock.patch.object(ToolGateway, "call", side_effect=RuntimeError("boom")):
            self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertEqual(got["detail"], "step failed after 3 tries")  # 1 try + 2 retries

    def test_refused_step_is_not_retried(self) -> None:
        t = self.task(self.alice, steps=[{"tool": "fs.read", "args": {"path": "missing.txt"}}], grants=["fs.read"],
                      max_retries=5)
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("refused", got["detail"])
        self.assertNotIn("step_retry", [e["event"] for e in got["log"]])


class UserIsolation(Base):
    def test_other_user_cannot_see_or_stop_my_task(self) -> None:
        t = self.task(self.alice)
        self.assertIsNone(self.svc.get_task(self.bob, t["id"]))
        self.assertEqual(self.svc.list_tasks(self.bob), [])
        self.assertFalse(self.svc.cancel_task(self.bob, t["id"]))
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "queued")

    def test_other_user_cannot_approve_my_action(self) -> None:
        target = self.sandbox(self.alice) / "old.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old", encoding="utf-8")
        t = self.task(self.alice, steps=[{"tool": "fs.delete", "args": {"path": "old.txt"}}], grants=["fs.delete"])
        self.run_all()
        self.assertFalse(decide_task(self.svc, self.bob, t["id"], approve=True))
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "needs_approval")

    def test_http_hides_other_users_tasks(self) -> None:
        server, port, token_a = self._serve(self.alice)
        _, _, token_b = self._serve(self.bob, server=server)
        try:
            t = self.task(self.alice)
            status, _ = self._http(port, "GET", f"/api/v1/tasks/{t['id']}", token_b)
            self.assertEqual(status, 404)
            status, _ = self._http(port, "POST", f"/api/v1/tasks/{t['id']}/cancel", token_b, {})
            self.assertEqual(status, 404)
            status, _ = self._http(port, "GET", f"/api/v1/tasks/{t['id']}", token_a)
            self.assertEqual(status, 200)
        finally:
            server.shutdown()
            server.server_close()


class LeaseAndRestart(Base):
    def test_creating_a_service_does_not_touch_a_live_task(self) -> None:
        t = self.task(self.alice)
        self._crash_running(t["id"], lease_until=time.time() + 600)  # another live process holds the lease
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))  # what a CLI command does
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "running")
        self.svc.worker.recover()  # the server's startup recovery must also leave a live lease alone
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "running")

    def test_expired_lease_is_reclaimed(self) -> None:
        t = self.task(self.alice)
        self._crash_running(t["id"], lease_until=time.time() - 1)
        self.svc.close()
        self.svc = Service(self.root, ScriptedModel(_model))
        self.assertEqual(self.svc.worker.recover(), 1)
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "queued")

    def test_heartbeat_renews_only_the_owners_lease(self) -> None:
        t = self.task(self.alice)
        self.assertTrue(self.svc.background.mark_running(t["id"], "owner-a"))
        db = sqlite3.connect(str(self.root / "background.db"))
        db.execute("UPDATE bg_tasks SET lease_until = 0 WHERE id = ?", (t["id"],))
        db.commit()
        db.close()
        self.svc.background.heartbeat(t["id"], "owner-b")  # not the owner: no change
        self._lease_until(t["id"], expect=0.0)
        self.svc.background.heartbeat(t["id"], "owner-a")
        self.assertGreater(self._lease_until(t["id"]), time.time())

    def _lease_until(self, task_id: str, expect: float | None = None) -> float:
        db = sqlite3.connect(str(self.root / "background.db"))
        value = db.execute("SELECT lease_until FROM bg_tasks WHERE id = ?", (task_id,)).fetchone()[0]
        db.close()
        if expect is not None:
            self.assertEqual(value, expect)
        return value


class CancelBeforeAStep(Base):
    def test_cancel_between_claim_and_action_stops_the_step(self) -> None:
        target = self.sandbox(self.alice) / "note.txt"
        t = self.task(self.alice)
        real_mark = BackgroundStore.mark_running

        def mark_then_cancel(store, task_id, owner_id):
            ok = real_mark(store, task_id, owner_id)
            self.svc.cancel_task(self.alice, task_id)  # the cancel lands before the action
            return ok

        with mock.patch.object(BackgroundStore, "mark_running", mark_then_cancel):
            self.run_all()
        self.assertFalse(target.exists())
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")


class Validation(Base):
    def test_only_known_fields_and_tools(self) -> None:
        with self.assertRaises(TaskError):
            validate_new_task({"goal": "x", "steps": [{"tool": "fs.read", "args": {}}], "grants": ["fs.read"],
                               "widen": True})
        with self.assertRaises(TaskError):
            validate_new_task({"goal": "x", "steps": [{"tool": "root.shell", "args": {}}], "grants": ["root.shell"]})

    def test_limits_are_bounded(self) -> None:
        base = {"goal": "x", "steps": [{"tool": "fs.read", "args": {}}], "grants": ["fs.read"]}
        with self.assertRaises(TaskError):
            validate_new_task({**base, "max_steps": 10_000})
        with self.assertRaises(TaskError):
            validate_new_task({**base, "max_retries": True})  # bool is not a count


class DashboardSafety(Base):
    def test_task_creation_needs_a_signed_in_user(self) -> None:
        server, port, _ = self._serve()
        try:
            status, _ = self._http(port, "POST", "/api/v1/tasks", None,
                                   {"goal": "x", "steps": [{"tool": "fs.read", "args": {}}], "grants": ["fs.read"]})
            self.assertEqual(status, 401)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
