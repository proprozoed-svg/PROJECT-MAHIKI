"""Desktop tools behind the gateway: screen.list_windows (tier 0) and app.open (tier 2).

Uses FakeBackend only. No test touches the real desktop.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.background import BackgroundStore
from mahiki.desktop import DesktopTools, FakeBackend
from mahiki.gateway import Denied, ToolGateway
from mahiki.service import ApiError, Service
from mahiki.users import User
import tests.keycheck_bypass  # noqa: F401  (approval logic tests; see the helper)


def _model(system: str, user: str) -> str:
    return ""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.backend = FakeBackend(["Notes", "Browser"])
        self.svc = Service(self.root, ScriptedModel(_model), desktop_backend=self.backend)
        created = self.svc.create_user("Alice")
        self.alice = User(id=created["user"]["id"], name="Alice")

    def tearDown(self) -> None:
        self.svc.close()
        self._tmp.cleanup()

    def open_task(self, app: str = "Calc", scope=("Calc",), dry_run: bool = False, **extra):
        body = {"goal": f"open {app}", "steps": [{"tool": "app.open", "args": {"name": app}}],
                "grants": ["app.open"], "app_scope": list(scope), "dry_run": dry_run}
        body.update(extra)
        return self.svc.create_task(self.alice, body)

    def run_all(self) -> None:
        for _ in range(50):
            if not self.svc.worker.run_once():
                return

    def approve_and_run(self, task_id: str) -> None:
        """A real open stops at needs_approval. The owner approves the exact action, then it runs."""
        self.assertEqual(self.svc.get_task(self.alice, task_id)["state"], "needs_approval")
        self.assertTrue(self.svc.decide_task(self.alice, task_id, approve=True))
        self.run_all()

    def journal_desktop_lines(self) -> list[dict]:
        path = self.root / "users" / self.alice.id / "journal.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r.get("event") == "desktop_open"]


class DenyByDefault(Base):
    def test_app_open_needs_a_grant(self) -> None:
        with self.assertRaises(ApiError) as ctx:
            self.svc.create_task(self.alice, {"goal": "x", "steps": [{"tool": "app.open", "args": {"name": "Calc"}}],
                                              "grants": [], "app_scope": ["Calc"]})
        self.assertEqual(ctx.exception.status, 400)

    def test_app_open_needs_an_app_in_scope(self) -> None:
        with self.assertRaises(ApiError) as ctx:
            self.open_task(app="Chrome", scope=("Calc",))
        self.assertEqual(ctx.exception.status, 400)

    def test_chat_gateway_has_no_desktop_handlers_so_app_open_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            gw = ToolGateway(Path(d) / "sandbox")
            with self.assertRaises(Denied):
                gw.call("chat", "app.open", {"name": "Calc"}, frozenset({"app.open"}))

    def test_no_backend_on_the_server_refuses_everything(self) -> None:
        self.svc.worker.desktop.backend = DesktopTools().backend  # NoBackend
        self.svc.worker.desktop.dry_run = False  # a real run, so the backend is actually asked
        t = self.open_task(dry_run=False)
        self.run_all()
        self.approve_and_run(t["id"])
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("refused", got["detail"])
        self.assertEqual(self.backend.opened, [])


class ScopeAndNames(Base):
    def test_scope_is_checked_at_the_handler_too(self) -> None:
        handlers = self.svc.worker.desktop.handlers(self.alice.id, self.svc.workspaces.journal_for(self.alice.id),
                                                    frozenset({"Calc"}))
        with self.assertRaises(Denied):
            handlers["app.open"]({"name": "Browser"})

    def test_shell_like_names_are_refused(self) -> None:
        with self.assertRaises(ApiError):
            self.open_task(app="Calc; rm -rf /", scope=("Calc; rm -rf /",))

    def test_list_windows_needs_its_grant_and_takes_no_args(self) -> None:
        with self.assertRaises(ApiError):
            self.svc.create_task(self.alice, {"goal": "x", "steps": [{"tool": "screen.list_windows", "args": {}}],
                                              "grants": []})
        handlers = self.svc.worker.desktop.handlers(self.alice.id, self.svc.workspaces.journal_for(self.alice.id),
                                                    frozenset())
        self.assertEqual(handlers["screen.list_windows"]({}), {"windows": ["Notes", "Browser"]})
        with self.assertRaises(Denied):
            handlers["screen.list_windows"]({"all": True})


class DryRunAndRealRun(Base):
    def test_dry_run_is_the_default_for_app_open_and_is_journaled(self) -> None:
        self.assertTrue(self.svc.worker.desktop.dry_run)
        t = self.open_task(dry_run=False)
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, [])  # nothing opened
        lines = self.journal_desktop_lines()
        self.assertEqual([(r["tool"], r["item"], r["decision"]) for r in lines], [("app.open", "Calc", "dry_run")])

    def test_real_open_when_dry_run_is_turned_off_and_journaled(self) -> None:
        self.svc.worker.desktop.dry_run = False
        t = self.open_task()
        self.run_all()
        self.approve_and_run(t["id"])
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, ["Calc"])
        self.assertEqual([r["decision"] for r in self.journal_desktop_lines()], ["started", "opened"])

    def test_failed_open_is_refused_not_retried_and_journaled(self) -> None:
        class Broken(FakeBackend):
            def open_app(self, name):
                raise RuntimeError("no such app")

        self.svc.worker.desktop.backend = Broken()
        self.svc.worker.desktop.dry_run = False
        t = self.open_task(max_retries=3)
        self.run_all()
        self.approve_and_run(t["id"])
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertNotIn("step_retry", [e["event"] for e in got["log"]])
        self.assertEqual([r["decision"] for r in self.journal_desktop_lines()], ["started", "failed"])


class ApprovalForRealOpen(Base):
    """A real app.open always waits for the owner to approve the exact action. Dry run never asks."""

    def setUp(self) -> None:
        super().setUp()
        self.svc.worker.desktop.dry_run = False

    def test_the_owner_sees_the_exact_action_and_nothing_opens_until_approval(self) -> None:
        t = self.open_task()
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "needs_approval")
        self.assertEqual(got["pending_approval"]["action"], 'app.open {"name": "Calc"}')
        self.assertEqual(self.backend.opened, [])

    def test_deny_cancels_and_opens_nothing(self) -> None:
        t = self.open_task()
        self.run_all()
        self.svc.decide_task(self.alice, t["id"], approve=False)
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")
        self.assertEqual(self.backend.opened, [])

    def test_one_approval_covers_one_open(self) -> None:
        t = self.open_task()
        self.run_all()
        self.svc.decide_task(self.alice, t["id"], approve=True)
        self.run_all()
        self.assertEqual(self.backend.opened, ["Calc"])
        again = self.open_task()
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, again["id"])["state"], "needs_approval")
        self.assertEqual(self.backend.opened, ["Calc"])  # the second one waits for its own yes

    def test_out_of_scope_is_refused_before_anyone_is_asked(self) -> None:
        t = self.open_task()
        db = sqlite3.connect(str(self.root / "background.db"))
        db.execute("UPDATE bg_tasks SET steps = ? WHERE id = ?",
                   (json.dumps([{"tool": "app.open", "args": {"name": "Browser"}}]), t["id"]))
        db.commit()
        db.close()
        self.run_all()
        got = self.svc.get_task(self.alice, t["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("changed outside the server", got["detail"])  # the signed row no longer matches
        self.assertNotIn("approval_requested", [e["event"] for e in got["log"]])

    def test_dry_run_still_needs_no_approval(self) -> None:
        self.svc.worker.desktop.dry_run = True
        t = self.open_task(dry_run=False)
        self.run_all()
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "done")
        self.assertEqual(self.backend.opened, [])


class KillAndStop(Base):
    def test_kill_switch_stops_a_queued_app_open(self) -> None:
        self.svc.worker.desktop.dry_run = False
        t = self.open_task()
        self.svc.kill_set_global(True, "test")
        self.assertFalse(self.svc.worker.run_once())
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")
        self.svc.kill_set_global(False, "test")
        self.assertEqual(self.backend.opened, [])

    def test_stop_between_claim_and_action_prevents_the_open(self) -> None:
        self.svc.worker.desktop.dry_run = False
        t = self.open_task()
        real_mark = BackgroundStore.mark_running

        def mark_then_cancel(store, task_id, owner_id):
            ok = real_mark(store, task_id, owner_id)
            self.svc.cancel_task(self.alice, task_id)
            return ok

        with mock.patch.object(BackgroundStore, "mark_running", mark_then_cancel):
            self.run_all()
        self.assertEqual(self.backend.opened, [])
        self.assertEqual(self.svc.get_task(self.alice, t["id"])["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
