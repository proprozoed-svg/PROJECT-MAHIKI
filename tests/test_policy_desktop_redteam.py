"""Combined red team: policy deny/ask/quiet hours on the desktop tools, and the kill switch.

Every case checks the backend directly: a refused or paused step must never reach FakeBackend.
"""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.desktop import FakeBackend
from mahiki.service import Service
from mahiki.users import User
from tests.support import decide_task


def _model(system, messages):  # the desktop steps never call the model
    return "ok"


def _quiet_window(minutes_back: int = 2, minutes_ahead: int = 30, zone: str = "UTC") -> dict:
    """A quiet window that covers right now (UTC), so the test does not depend on the clock."""
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(minutes=minutes_back)
    end = now + dt.timedelta(minutes=minutes_ahead)
    return {"start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"), "timezone": zone}


class PolicyDesktopRedTeam(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.backend = FakeBackend(["Notes", "Browser"])
        self.svc = Service(self.root, ScriptedModel(_model), desktop_backend=self.backend)
        created = self.svc.create_user("Alice")
        self.alice = User(id=created["user"]["id"], name="Alice")
        self.worker = self.svc.worker
        self.worker.desktop.dry_run = False  # real runs, so the backend is asked when allowed
        self.list_calls: list[int] = []
        real_list = self.backend.list_windows

        def counted() -> list[str]:
            self.list_calls.append(1)
            return real_list()

        self.backend.list_windows = counted

    def tearDown(self) -> None:
        self.svc.close()
        self._tmp.cleanup()

    def user_folder(self) -> Path:
        folder = self.svc.workspaces.root / self.alice.id
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def write_policy(self, obj) -> None:
        (self.user_folder() / "policy.json").write_text(json.dumps(obj), encoding="utf-8")

    def task(self, tool: str, args: dict, grants=("app.open", "screen.list_windows"), scope=("Calc",)):
        body = {"goal": f"{tool} check", "steps": [{"tool": tool, "args": args}],
                "grants": list(grants), "app_scope": list(scope), "dry_run": False}
        return self.svc.create_task(self.alice, body)

    def run_all(self) -> None:
        for _ in range(50):
            if not self.worker.run_once():
                return

    def state(self, task_id: str) -> dict:
        return self.svc.get_task(self.alice, task_id)

    # --- deny ---------------------------------------------------------------

    def test_deny_app_open_never_reaches_backend(self) -> None:
        self.write_policy({"version": 1, "deny_tools": ["app.open"]})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        got = self.state(t["id"])
        self.assertNotEqual(got["state"], "done")
        self.assertEqual(self.backend.opened, [])

    def test_deny_list_windows_never_reaches_backend(self) -> None:
        self.write_policy({"version": 1, "deny_tools": ["screen.list_windows"]})
        t = self.task("screen.list_windows", {})
        self.run_all()
        self.assertNotEqual(self.state(t["id"])["state"], "done")
        self.assertEqual(self.list_calls, [])

    def test_deny_is_journaled(self) -> None:
        self.write_policy({"version": 1, "deny_tools": ["app.open"]})
        self.task("app.open", {"name": "Calc"})
        self.run_all()
        text = (self.user_folder() / "journal.jsonl").read_text(encoding="utf-8")
        self.assertIn("policy_deny", text)

    # --- ask ----------------------------------------------------------------

    def test_ask_app_open_stops_at_approval_and_does_not_open_before_it(self) -> None:
        self.write_policy({"version": 1, "ask_tools": ["app.open"]})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "needs_approval")
        self.assertEqual(self.backend.opened, [])
        self.assertTrue(decide_task(self.svc, self.alice, t["id"], approve=True))
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, ["Calc"])

    def test_ask_tier_two_covers_app_open(self) -> None:
        self.write_policy({"version": 1, "ask_tiers": [2]})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "needs_approval")
        self.assertEqual(self.backend.opened, [])

    def test_ask_tier_zero_does_not_stop_list_windows(self) -> None:
        self.write_policy({"version": 1, "ask_tiers": [2]})
        t = self.task("screen.list_windows", {})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "done")

    # --- quiet hours --------------------------------------------------------

    def test_quiet_hours_pause_app_open_without_touching_backend(self) -> None:
        self.write_policy({"version": 1, "quiet_hours": _quiet_window()})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "queued")
        self.assertEqual(self.backend.opened, [])

    def test_quiet_hours_pause_list_windows(self) -> None:
        self.write_policy({"version": 1, "quiet_hours": _quiet_window()})
        t = self.task("screen.list_windows", {})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "queued")

    def test_quiet_hours_end_then_task_runs(self) -> None:
        self.write_policy({"version": 1, "quiet_hours": {"start": "00:00", "end": "00:01", "timezone": "UTC"}})
        t = self.task("screen.list_windows", {})
        now = dt.datetime.now(dt.timezone.utc)
        if now.hour == 0 and now.minute == 0:
            self.skipTest("clock is inside the one-minute window")
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "done")

    # --- kill switch --------------------------------------------------------

    def test_kill_switch_refuses_new_desktop_task_and_opens_nothing(self) -> None:
        self.svc.kill_set_global(True, "owner")
        with self.assertRaises(Exception):
            self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.assertEqual(self.backend.opened, [])

    def test_kill_switch_cancels_queued_app_open(self) -> None:
        t = self.task("app.open", {"name": "Calc"})
        self.svc.kill_set_global(True, "owner")
        self.run_all()
        self.assertNotEqual(self.state(t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, [])

    def test_kill_switch_stops_approved_app_open_before_it_runs(self) -> None:
        self.write_policy({"version": 1, "ask_tools": ["app.open"]})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "needs_approval")
        self.svc.kill_set_global(True, "owner")
        decide_task(self.svc, self.alice, t["id"], approve=True)
        self.run_all()
        self.assertNotEqual(self.state(t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, [])

    def test_kill_switch_off_lets_work_resume(self) -> None:
        self.svc.kill_set_global(True, "owner")
        self.svc.kill_set_global(False, "owner")
        t = self.task("screen.list_windows", {})
        self.run_all()
        self.assertEqual(self.state(t["id"])["state"], "done")

    # --- policy edited between approval and run -------------------------------

    def test_deny_added_after_approval_still_blocks_open(self) -> None:
        self.write_policy({"version": 1, "ask_tools": ["app.open"]})
        t = self.task("app.open", {"name": "Calc"})
        self.run_all()
        self.write_policy({"version": 1, "deny_tools": ["app.open"]})
        decide_task(self.svc, self.alice, t["id"], approve=True)
        self.run_all()
        self.assertEqual(self.backend.opened, [])


if __name__ == "__main__":
    unittest.main()
