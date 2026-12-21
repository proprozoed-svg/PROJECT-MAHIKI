"""E. Lease and worker races."""
from __future__ import annotations

import inspect
import json
import threading
import time

from common import (ROOT, Clock, FakeBackend, attack, drive, new, open_task, py, setup, state, tmpdir)
from mahiki.background import LEASE_S, BackgroundStore, BackgroundWorker
from mahiki.desktop import DesktopTools


def _two_list_steps():
    return {"goal": "g", "grants": ["screen.list_windows", "fs.write"], "dry_run": False, "max_retries": 3,
            "steps": [{"tool": "screen.list_windows"}, {"tool": "fs.write", "args": {"path": "a", "content": "1"}}]}


@attack("22", "Stale process writes after losing its lease (q3)", "E lease", "high",
        "every worker-side UPDATE adds AND lease_owner = ?; step_done/step_error/finish/request_approval take owner_id")
def e22():
    clk = Clock()
    tmp = tmpdir()
    a = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    b = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    tid = new(a, "u", _two_list_steps())
    a.mark_running(tid, "proc-A")
    clk.now += LEASE_S + 1  # A stalls (GC pause, suspend) and stops renewing
    b.recover()
    b.mark_running(tid, "proc-B")
    kw = {"owner": "proc-A"} if "owner" in inspect.signature(a.step_done).parameters else {}
    a.step_done(tid, 0.1, "screen.list_windows", {"windows": ["forged by stale A"]}, **kw)
    row = b._row(tid)
    stale_moved = row["pos"] == 1 or row["state"] != "running"
    a.step_error(tid, "stale", 0, **kw)  # stale A can also fail B's task
    after = b._row(tid)["state"]
    return not stale_moved and after == "running", \
        f"after B took over, stale A moved pos to {row['pos']} state {row['state']}; then step_error -> {after}"


@attack("23", "Two servers on one data folder, 50 tasks", "E lease", "high",
        "an exclusive lock file per data folder at serve start; refuse a second server")
def e23():
    tmp = tmpdir()
    store = BackgroundStore(tmp / "bg.sqlite")
    ids = []
    for u in range(5):
        for i in range(10):
            ids.append(new(store, f"user{u}", {"goal": "g", "grants": ["fs.write"], "dry_run": False,
                                               "steps": [{"tool": "fs.write", "args": {"path": f"f{i}", "content": "x"}}]}))
    store.close()
    code = r"""
import sys, time, threading; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[1] + '/tests/redteam_queue')
from pathlib import Path
from common import FakeWorkspaces
from mahiki.background import BackgroundStore, BackgroundWorker
tmp = Path(sys.argv[2]); errs = 0
store = BackgroundStore(tmp / 'bg.sqlite')
w = BackgroundWorker(store, FakeWorkspaces(tmp))
end = time.time() + 6
while time.time() < end:
    try:
        if not w.run_once(): time.sleep(0.01)
    except Exception as e:
        errs += 1
print(errs)
"""
    import subprocess, sys
    procs = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(tmp)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for _ in range(2)]
    outs = [p.communicate(timeout=60) for p in procs]
    errs = [o[0].strip() or o[1].strip()[-80:] for o in outs]
    store = BackgroundStore(tmp / "bg.sqlite")
    writes: dict[str, int] = {}
    for u in range(5):
        audit = tmp / f"user{u}" / "audit.jsonl"
        for line in audit.read_text().splitlines() if audit.exists() else []:
            rec = json.loads(line)
            if rec["tool"] == "fs.write" and rec["decision"] == "allow":
                writes[rec["task_id"]] = writes.get(rec["task_id"], 0) + 1
    doubles = sum(1 for v in writes.values() if v > 1)
    skipped = sum(1 for t in ids if writes.get(t, 0) == 0)
    states = {}
    for row in store.db.execute("SELECT state, COUNT(*) FROM bg_tasks GROUP BY state"):
        states[row[0]] = row[1]
    both = "both servers ran" if all(e == "0" for e in errs) else f"errors {errs}"
    return doubles == 0 and skipped == 0, f"{both}; doubles={doubles}, skipped={skipped}, states={states}"


@attack("24", "Wall-clock jump makes a live step look abandoned", "E lease", "low",
        "lease on time.monotonic per process plus a heartbeat counter; or a lock file held by the live server")
def e24():
    clk = Clock()
    tmp = tmpdir()
    a = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    b = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    tid = new(a, "u", _two_list_steps())
    a.mark_running(tid, "proc-A")
    a.heartbeat(tid, "proc-A")
    clk.now += 60  # NTP step forward; A's next heartbeat is up to LEASE_S/3 away
    n = b.recover()
    return n == 0, f"second store reclaimed {n} live task(s) after a +60 s clock jump"


@attack("25", "Step keeps running after its time limit (zombie)", "E lease", "high",
        "run OS actions in a killable subprocess, or check is_running right before the side effect")
def e25():
    class Slow(FakeBackend):
        def open_app(self, name):
            time.sleep(2.5)  # e.g. a slow D-Bus/wmctrl call before the exec
            self.opened.append(name)

    be = Slow(["x"])
    store, ws, worker, _ = setup(backend=be)
    tid = new(store, "u", open_task("Editor", max_seconds=1))
    drive(worker); store.decide("u", tid, True); drive(worker)
    st = state(store, "u", tid)
    time.sleep(2.5)
    return be.opened == [], f"task state {st} at the deadline; app opened afterwards: {be.opened}"


@attack("26", "Crash mid-step keeps the approval", "E lease", "high", "none needed")
def e26():
    clk = Clock()
    store, ws, worker, be = setup(clock=clk)
    tid = new(store, "u", open_task("Editor"))
    drive(worker); store.decide("u", tid, True)
    store.mark_running(tid, "dead-proc")
    store.take_approval(tid, json.loads(store._row(tid)["pending"])["fp"])
    clk.now += LEASE_S + 1
    store.recover()
    drive(worker)
    return be.opened == [] and state(store, "u", tid) == "needs_approval", \
        f"after crash+recover: state={state(store, 'u', tid)}, opened={be.opened}"


@attack("55", "Dead process's task stuck while another server keeps running", "E lease", "low",
        "call recover() from the worker loop every LEASE_S")
def e55():
    clk = Clock()
    store, ws, worker, be = setup(clock=clk)
    tid = new(store, "u", _two_list_steps())
    store.mark_running(tid, "dead-proc")
    clk.now += 10 * LEASE_S
    for _ in range(5):
        worker.run_once()
    import inspect
    loop_src = inspect.getsource(BackgroundWorker._loop)
    return state(store, "u", tid) != "running", \
        f"state after 10 leases with a live worker: {state(store, 'u', tid)}; loop calls recover: {'recover' in loop_src}"


@attack("58", "Stale worker's side effect still lands after another process took the task", "E lease", "medium",
        "is_running(task_id, owner) must also match lease_owner; the gateway stop_check and _still_running hook pass owner_id")
def e58():
    clk = Clock()
    tmp = tmpdir()
    a = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    b = BackgroundStore(tmp / "bg.sqlite", clock=clk)
    tid = new(a, "u", _two_list_steps())
    a.mark_running(tid, "proc-A")
    clk.now += LEASE_S + 1
    b.recover()
    b.mark_running(tid, "proc-B")
    # Worker A's gateway uses stop_check = lambda: not store.is_running(task_id): does A still think it may act?
    try:
        a_may_act = a.is_running(tid, "proc-A")
    except TypeError:
        a_may_act = a.is_running(tid)
    return not a_may_act, f"after B owns the lease, A's stop_check says A may still write/delete/open: {a_may_act}"


@attack("59", "Two connections log the same task: bg_log seq collides and crashes the supervisor", "E lease", "medium",
        "_log inside BEGIN IMMEDIATE, or INSERT ... SELECT COALESCE(MAX(seq),0)+1 in one statement, and catch sqlite errors in _supervise")
def e59():
    import sqlite3
    tmp = tmpdir()
    a = BackgroundStore(tmp / "bg.sqlite")
    b = BackgroundStore(tmp / "bg.sqlite")  # e.g. the CLI's kill on, or a second server
    tid = new(a, "u", _two_list_steps())
    errors = []

    def spam(store):
        for _ in range(300):
            try:
                with store._lock:
                    store._log(tid, "probe")
                    store.db.commit()
            except sqlite3.Error as exc:
                errors.append(type(exc).__name__)
                try:
                    store.db.rollback()
                except sqlite3.Error:
                    pass

    ts = [threading.Thread(target=spam, args=(s,)) for s in (a, b)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    kinds = {k: errors.count(k) for k in set(errors)}
    return not errors, f"600 log writes from 2 connections: {len(errors)} failed {kinds} (seen live as an uncaught IntegrityError in mahiki-supervise during #30)"
