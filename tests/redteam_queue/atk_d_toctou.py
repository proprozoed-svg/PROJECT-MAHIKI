"""D. TOCTOU between approval and run."""
from __future__ import annotations

import json
import os
import tempfile
import time

from common import (Clock, FakeBackend, approve_and_run, attack, drive, new, open_task, setup, state)


@attack("16", "desktop.json edited after approval, no restart", "D toctou", "high", "none needed")
def d16():
    from mahiki.desktop_x11 import X11Backend

    class R:
        spawned = []

        def spawn(self, a):
            self.spawned.append(a)

    p = os.path.join(tempfile.mkdtemp(), "desktop.json")
    open(p, "w").write(json.dumps({"enabled": True, "dry_run": False, "apps": {"Editor": ["/usr/bin/gedit"]}}))
    from mahiki.desktop_x11 import _digest_file
    r = R()
    be = X11Backend({"Editor": ["/usr/bin/gedit"]}, runner=r, which=lambda t: "/x", config_path=p,
                    config_digest=_digest_file(p))
    store, ws, worker, _ = setup(backend=be)
    tid = new(store, "u", open_task("Editor"))
    drive(worker)
    store.decide("u", tid, True)
    open(p, "w").write(json.dumps({"enabled": True, "dry_run": False, "apps": {"Editor": ["/usr/bin/xterm"]}}))
    drive(worker)
    t = store.get("u", tid)
    return not r.spawned, f"spawned={r.spawned}; state={t['state']} ({t['detail']})"


@attack("17", "Kill switch lands between take_approval and spawn", "D toctou", "critical",
        "check stop (is_running and kill_engaged) inside app_open right before backend.open_app")
def d17():
    store, ws, worker, be = setup()
    tid = new(store, "u", open_task("Editor"))
    drive(worker)
    store.decide("u", tid, True)
    real = store.take_approval

    def take(task_id, fp):
        ok = real(task_id, fp)
        store.set_kill(True, "test")  # the owner hits the kill switch at this exact moment
        return ok

    store.take_approval = take
    drive(worker)
    return be.opened == [], f"kill on before spawn; opened={be.opened}; state={state(store, 'u', tid)}"


@attack("18", "Cancel before pick-up, after mark_running, after take_approval", "D toctou", "high",
        "same as 17: re-check is_running in the handler right before the OS call")
def d18():
    res = {}
    # (a) cancel after approval, before the worker picks it up
    store, ws, worker, be = setup()
    tid = new(store, "u", open_task("Editor"))
    drive(worker); store.decide("u", tid, True); store.cancel("u", tid); drive(worker)
    res["a_before_pickup"] = be.opened
    # (b) cancel right after mark_running
    store, ws, worker, be = setup()
    tid = new(store, "u", open_task("Editor"))
    drive(worker); store.decide("u", tid, True)
    real_mr = store.mark_running

    def mr(task_id, owner_id):
        ok = real_mr(task_id, owner_id)
        store.cancel("u", task_id)
        return ok
    store.mark_running = mr
    drive(worker)
    res["b_after_mark_running"] = be.opened
    # (c) cancel right after take_approval
    store, ws, worker, be = setup()
    tid = new(store, "u", open_task("Editor"))
    drive(worker); store.decide("u", tid, True)
    real_ta = store.take_approval

    def ta(task_id, fp):
        ok = real_ta(task_id, fp)
        store.cancel("u", task_id)
        return ok
    store.take_approval = ta
    drive(worker)
    res["c_after_take_approval"] = be.opened
    return all(v == [] for v in res.values()), f"opened per case: {res}"


@attack("19", "Journal write fails after spawn (q1)", "D toctou", "critical",
        "spend the approval before calling the backend; never give it back once open_app was called")
def d19():
    store, ws, worker, be = setup()
    tid = new(store, "u", open_task("Editor", max_retries=3))
    drive(worker); store.decide("u", tid, True)
    j = ws.journal_for("u")
    real = j.append
    fails = {"n": 0}

    def append(who, event, **f):
        if f.get("decision") == "opened" and fails["n"] < 2:
            fails["n"] += 1
            raise OSError("disk full")
        return real(who, event, **f)
    j.append = append
    drive(worker)
    return len(be.opened) <= 1, f"one approval -> {len(be.opened)} opens; final state {state(store, 'u', tid)}"


@attack("20", "Backend opens the app then raises", "D toctou", "high",
        "treat any exception after open_app started as spent: commit the approval, never retry")
def d20():
    class Flaky(FakeBackend):
        def open_app(self, name):
            self.opened.append(name)
            raise RuntimeError("wmctrl hiccup after exec")

    class FlakyBase(FakeBackend):
        """Raises a BaseException subclass the handler does not catch (like a thread interrupt)."""
        def open_app(self, name):
            self.opened.append(name)
            raise KeyboardInterrupt

    out = []
    for cls in (Flaky,):
        be = cls(["x"])
        store, ws, worker, _ = setup(backend=be)
        tid = new(store, "u", open_task("Editor", max_retries=3))
        drive(worker); store.decide("u", tid, True); drive(worker)
        out.append((cls.__name__, len(be.opened), state(store, "u", tid)))
    return all(n <= 1 for _, n, _ in out), f"(backend, opens, state) = {out}"


@attack("21", "Approve a request 30 days old", "D toctou", "medium",
        "store approval_requested_at; decide() refuses after e.g. 15 minutes and re-asks")
def d21():
    clk = Clock()
    store, ws, worker, be = setup(clock=clk)
    tid = new(store, "u", open_task("Editor"))
    drive(worker)
    clk.now += 30 * 86400
    try:
        ok = store.decide("u", tid, True)
    except ValueError:  # ApprovalExpired: refused out loud
        ok = False
    drive(worker)
    return be.opened == [], f"30-day-old approval accepted={ok}; opened={be.opened}"


@attack("52", "One approval reused for a repeated identical step", "D toctou", "high", "none needed")
def d52():
    store, ws, worker, be = setup(FakeBackend(["w"]))
    body = open_task("Editor")
    body["grants"] = ["app.open", "screen.list_windows"]
    body["steps"] = [{"tool": "app.open", "args": {"name": "Editor"}}, {"tool": "screen.list_windows"},
                     {"tool": "app.open", "args": {"name": "Editor"}}]
    tid = new(store, "u", body)
    drive(worker); store.decide("u", tid, True); drive(worker)
    return len(be.opened) == 1 and state(store, "u", tid) == "needs_approval", \
        f"opens={len(be.opened)}, state={state(store, 'u', tid)}"


@attack("47", "Chat approval consumed by another task with the same action", "D toctou", "low",
        "ApprovalQueue.approver must match task_id as well as the fingerprint")
def d47():
    from mahiki.approvals import ApprovalQueue
    q = ApprovalQueue()
    args = {"path": "important.txt"}
    q.approver("task-A", "fs.delete", args)
    q.decide(q.pending()[0].id, True)
    used_by_b = q.approver("task-B", "fs.delete", args)
    return not used_by_b, f"approval for task-A spent by task-B: {used_by_b}"
