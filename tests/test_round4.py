"""Round 4 on PR #14: one shared file lock per user, and a parallel run of mixed tasks.

- The lock test proves chat and background writes to one user's sandbox wait for each other.
- The stress test runs 50 mixed tasks (writes, reads, dry runs, stops and a kill switch) while the
  worker runs in its own thread. It then checks that nothing is half-written or lost, and that each
  user's journal chain still verifies.
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.journal import verify
from mahiki.service import ApiError, Service
from mahiki.users import User


def _model(system: str, user: str) -> str:
    return ""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.svc = Service(self.root, ScriptedModel(_model))

    def tearDown(self) -> None:
        self.svc.worker.stop()
        self.svc.close()
        self._tmp.cleanup()

    def _user(self, name: str) -> User:
        created = self.svc.create_user(name)
        return User(id=created["user"]["id"], name=name)

    def sandbox(self, user: User) -> Path:
        path = self.root / "users" / user.id / "sandbox"
        path.mkdir(parents=True, exist_ok=True)
        return path


class SharedFileLock(Base):
    def test_chat_and_background_writes_wait_for_the_same_lock(self) -> None:
        alice = self._user("Alice")
        lock = self.svc.workspaces.file_lock(alice.id)
        self.sandbox(alice)
        with self.svc.workspaces.locked(alice.id) as chat_ws:
            self.assertIs(chat_ws.gateway.file_lock, lock)  # chat uses the shared lock

        task = self.svc.create_task(alice, {
            "goal": "write from background", "steps": [{"tool": "fs.write", "args": {"path": "bg.txt", "content": "bg"}}],
            "grants": ["fs.write"], "dry_run": False,
        })
        done = {}

        def background() -> None:
            self.svc.worker.run_once()
            done["bg"] = True

        def chat() -> None:
            with self.svc.workspaces.locked(alice.id) as ws:
                ws.gateway.call("chat-task", "fs.write", {"path": "chat.txt", "content": "chat"}, frozenset({"fs.write"}))
            done["chat"] = True

        with lock:  # someone else is writing this user's sandbox right now
            threads = [threading.Thread(target=background), threading.Thread(target=chat)]
            for t in threads:
                t.start()
            time.sleep(0.3)
            self.assertFalse(done)  # neither write got in
            self.assertFalse((self.sandbox(alice) / "bg.txt").exists())
            self.assertFalse((self.sandbox(alice) / "chat.txt").exists())
        for t in threads:
            t.join(5)
        self.assertEqual(done, {"bg": True, "chat": True})
        self.assertEqual((self.sandbox(alice) / "bg.txt").read_text(encoding="utf-8"), "bg")
        self.assertEqual((self.sandbox(alice) / "chat.txt").read_text(encoding="utf-8"), "chat")
        self.assertEqual(self.svc.get_task(alice, task["id"])["state"], "done")


class MixedTasksInParallel(Base):
    TASKS = 50

    def test_fifty_mixed_tasks_lose_nothing_and_the_journal_verifies(self) -> None:
        alice, bob = self._user("Alice"), self._user("Bob")
        users = [alice, bob]
        for user in users:
            (self.sandbox(user) / "seed.txt").write_text("seed", encoding="utf-8")
        self.svc.worker.start()

        created: list[tuple[User, dict, str, str, str]] = []  # (owner, task, kind, path, content)
        refused = 0
        for i in range(self.TASKS):
            owner = users[i % 2]
            kind = ("write", "read", "dry")[i % 3]
            content = f"content-{i}"
            path = f"{kind}{i}.txt"
            if kind == "write":
                step = {"tool": "fs.write", "args": {"path": path, "content": content}}
                grants, dry = ["fs.write"], False
            elif kind == "read":
                step = {"tool": "fs.read", "args": {"path": "seed.txt"}}
                grants, dry = ["fs.read"], False
            else:
                step = {"tool": "fs.write", "args": {"path": path, "content": content}}
                grants, dry = ["fs.write"], True
            try:
                task = self.svc.create_task(owner, {"goal": f"task {i}", "steps": [step], "grants": grants,
                                                    "dry_run": dry, "max_steps": 5})
                created.append((owner, task, kind, path, content))
            except ApiError:
                refused += 1  # refused while the kill switch is on
            if i == 25:
                self.svc.kill_set_global(True, "stress test")  # stops everything active
            if i == 30:
                self.svc.kill_set_global(False, "stress test")  # released again
            if i % 7 == 3 and created:
                owner, task, _, _, _ = created[-1]
                self.svc.cancel_task(owner, task["id"])  # an ordinary stop, mid-run
            time.sleep(0.002)

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            states = [self.svc.get_task(owner, task["id"])["state"] for owner, task, _, _, _ in created]
            if all(s in ("done", "failed", "cancelled") for s in states):
                break
            time.sleep(0.05)
        self.svc.worker.stop()

        self.assertEqual(len(created) + refused, self.TASKS)
        self.assertGreater(refused, 0)  # the kill switch really refused some
        self.assertTrue(all(s in ("done", "failed", "cancelled") for s in states), states)

        for owner, task, kind, path, content in created:
            state = self.svc.get_task(owner, task["id"])["state"]
            target = self.sandbox(owner) / path
            if kind == "write":
                if state == "done":
                    self.assertEqual(target.read_text(encoding="utf-8"), content)  # nothing lost
                elif target.exists():
                    self.assertEqual(target.read_text(encoding="utf-8"), content)  # never half-written
            elif kind == "dry":
                self.assertFalse(target.exists())  # dry run writes nothing
            else:
                self.assertIn(state, ("done", "cancelled", "failed"))

        final = [self.svc.get_task(owner, task["id"])["state"] for owner, task, _, _, _ in created]
        self.assertGreater(final.count("done"), 0)  # work really completed
        self.assertGreater(final.count("cancelled"), 0)  # stops and the kill switch really cancelled some

        for user in users:
            leftovers = [p.name for p in self.sandbox(user).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])
            ok, count = verify(self.root / "users" / user.id / "journal.jsonl")
            self.assertTrue(ok)
            self.assertGreater(count, 0)


if __name__ == "__main__":
    unittest.main()
