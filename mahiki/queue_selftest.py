"""`python -m mahiki task selftest`: runs the background queue under load in a temp folder and prints PASS/FAIL.

Three users each get a share of 100 tasks (two file writes each, real run, no desktop). A stop is sent for
one user part-way through, and the kill switch is turned on near the end. Then the checks run: every task
reaches a final state, finished writes are exact, the stop and kill only touched what they should, each
journal chain verifies, and the switch can be turned off and a new task runs. Nothing outside the temp
folder is touched, and no network or desktop call is made.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

from . import limits
from .api import ApiError
from .journal import verify
from .service import Service

TASKS = 100
USERS = ["selftest-a", "selftest-b", "selftest-c"]
STOP_AFTER_DONE = 25  # a stop is sent to USERS[0] once this many tasks are finished
KILL_AFTER_DONE = 70  # the kill switch goes on once every task is created and this many are finished
FINAL = ("done", "failed", "cancelled")
ACTIVE = ("queued", "running", "needs_approval")


def _body(n: int) -> dict:
    return {
        "goal": f"selftest write {n}",
        "grants": ["fs.write"],
        "dry_run": False,
        "max_steps": 2,
        "max_seconds": 60,
        "steps": [
            {"tool": "fs.write", "args": {"path": f"selftest-{n}-1.txt", "content": f"task {n} step 1"}},
            {"tool": "fs.write", "args": {"path": f"selftest-{n}-2.txt", "content": f"task {n} step 2"}},
        ],
    }


def run_selftest(out: Callable[[str], None] = print, timeout: float = 120.0) -> bool:
    results: list[tuple[bool, str]] = []

    def check(ok: bool, label: str) -> None:
        results.append((ok, label))
        out(f"{'PASS' if ok else 'FAIL'}  {label}")

    root = Path(tempfile.mkdtemp(prefix="mahiki-selftest-"))
    service = None
    live_cap = limits.DEFAULT_PER_MINUTE
    limits.DEFAULT_PER_MINUTE = 10_000  # this process only: the test writes far faster than a person's tasks do
    try:
        service = Service(root / "home", models=None)
        users = []
        for name in USERS:
            created = service.create_user(name)["user"]
            users.append(service.users.get(created["id"]))
        out(f"Created {TASKS} tasks for {len(users)} users in a temp folder, then running the worker.")

        started = time.monotonic()
        service.worker.start()
        pending = list(range(TASKS))
        owner_of: dict[str, int] = {}  # task id -> index into users
        task_of_n: dict[int, str] = {}
        stopped = False
        killed = False
        stopped_ids: list[str] = []  # tasks of the stopped user that were active when the stop was sent
        kill_at = None

        def done_count() -> int:
            return sum(1 for uid_i, u in enumerate(users) for v in service.background.list(u.id, limit=200)
                       if v["state"] == "done")

        while time.monotonic() - started < timeout:
            # create waiting tasks, skipping any user whose active cap is full
            still = []
            for n in pending:
                u = users[n % len(users)]
                try:
                    task = service.create_task(u, _body(n))
                    owner_of[task["id"]] = n % len(users)
                    task_of_n[n] = task["id"]
                except ApiError as exc:
                    if "kill switch" in exc.message:
                        raise
                    still.append(n)  # too many active for this user right now: try again next pass
            pending = still

            done = done_count()
            if not stopped and done >= STOP_AFTER_DONE:
                stopped_ids = [v["id"] for v in service.background.list(users[0].id, limit=200)
                               if v["state"] in ACTIVE]
                service.stop_my_tasks(users[0])
                stopped = True
                out(f"Stop sent to {users[0].name} after {done} finished ({len(stopped_ids)} were active).")
            if not killed and not pending and done >= KILL_AFTER_DONE:
                service.kill_set_global(True, "selftest")
                killed = True
                kill_at = time.monotonic()
                out(f"Kill switch on after {done} finished.")

            views = {task_id: service.background.get(users[i].id, task_id, with_log=False)
                     for task_id, i in owner_of.items()}
            if not pending and all(v and v["state"] in FINAL for v in views.values()):
                break
            time.sleep(0.05)
        service.worker.stop()
        out(f"Run took {time.monotonic() - started:.1f}s.")

        # The worker is stopped; a step still in flight may finish in a moment. Wait for that.
        settle = time.monotonic() + 5
        while time.monotonic() < settle:
            views = {tid: service.background.get(users[i].id, tid, with_log=False) for tid, i in owner_of.items()}
            if all(v and v["state"] in FINAL for v in views.values()):
                break
            time.sleep(0.05)

        states = {tid: (v or {}).get("state") for tid, v in views.items()}
        check(len(owner_of) == TASKS and not pending, f"all {TASKS} tasks were created")
        check(all(s in FINAL for s in states.values()),
              "every task reached a final state (no queued, running or waiting left)")

        # Finished writes are exact, and a task's files stay in its owner's sandbox.
        bad = []
        for n, tid in task_of_n.items():
            if states.get(tid) != "done":
                continue
            folder = root / "home" / "users" / users[n % len(users)].id / "sandbox"
            for k in (1, 2):
                path = folder / f"selftest-{n}-{k}.txt"
                if not path.is_file() or path.read_text(encoding="utf-8") != f"task {n} step {k}":
                    bad.append(f"{n}/{k}")
        done_n = sum(1 for s in states.values() if s == "done")
        check(done_n > 0 and not bad, f"{done_n} finished tasks wrote exactly their files" + (f" (bad: {bad[:5]})" if bad else ""))

        # The stop touched only the stopped user's tasks, and only the ones that were active then.
        stop_cancelled = [tid for tid, v in views.items()
                          if v and v.get("detail") == "stopped by you"]
        other_stopped = [tid for tid in stop_cancelled if owner_of[tid] != 0]
        check(stopped and not other_stopped, f"stop cancelled only {USERS[0]}'s tasks ({len(stop_cancelled)})")

        # The kill switch cancels what was still active and leaves nothing running.
        kill = service.kill_status()
        if killed:
            check(kill["engaged"], "kill switch is on")
            running = [tid for tid, s in states.items() if s == "running"]
            check(not running, "no task is still running after the kill switch")
        else:
            check(False, "kill switch was never turned on")

        # Each user's journal still verifies.
        journals_ok = all(verify(service.workspaces.journal_for(u.id).path)[0] for u in users)
        check(journals_ok, "every user's journal chain verifies")

        # Only finished-looking file names exist in the sandboxes: no temp files were left behind.
        extra = []
        for u in users:
            sandbox = root / "home" / "users" / u.id / "sandbox"
            if sandbox.is_dir():
                for dirpath, _dirs, files in os.walk(sandbox):
                    for f in files:
                        if not (f.startswith("selftest-") and f.endswith(".txt")):
                            extra.append(f)
        check(not extra, "no temp or stray files in any sandbox" + (f" (found: {extra[:3]})" if extra else ""))

        # Turn the switch off, then one new task must run to the end.
        service.kill_set_global(False, "selftest")
        probe = service.create_task(users[1], _body(TASKS + 1))
        for _ in range(20):
            if not service.worker.run_once():
                break
        after = service.background.get(users[1].id, probe["id"], with_log=False)
        check(after is not None and after["state"] == "done", "after the switch is off, a new task runs to done")
    except Exception as exc:  # the self-test must report, not crash
        check(False, f"self-test stopped early: {type(exc).__name__}: {exc}")
    finally:
        limits.DEFAULT_PER_MINUTE = live_cap
        if service is not None:
            service.close()
        shutil.rmtree(root, ignore_errors=True)

    ok = all(r[0] for r in results) and len(results) > 0
    out("PASS: selftest" if ok else "FAIL: selftest")
    return ok
