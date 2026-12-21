"""F. Kill switch races."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

from common import (ROOT, FakeBackend, Server, attack, drive, new, open_task, py, setup, state, tmpdir)
from mahiki.background import BackgroundStore, BackgroundWorker, validate_new_task


@attack("27", "Create races a kill-on from the command line (another process)", "F kill", "high",
        "create(): BEGIN IMMEDIATE, then check kill and insert in that one transaction")
def f27():
    tmp = tmpdir()
    store = BackgroundStore(tmp / "bg.sqlite")
    real = store.kill_engaged
    holder = {}

    def slow_kill_engaged():
        v = real()
        # The CLI turns the kill switch on in a separate process right now, while create is between check and insert.
        holder["cli"] = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]);"
             "from mahiki.background import BackgroundStore;"
             "print(BackgroundStore(sys.argv[2]).set_kill(True, 'local command line'))",
             str(ROOT), str(tmp / "bg.sqlite")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.5)
        return v

    store.kill_engaged = slow_kill_engaged
    try:
        tid = store.create("u", validate_new_task({"goal": "g", "grants": ["fs.read"],
                                                   "steps": [{"tool": "fs.read", "args": {"path": "a"}}]}))
    except Exception as exc:
        holder["cli"].communicate(timeout=30)
        return True, f"create refused: {exc}"
    store.kill_engaged = real
    out, err = holder["cli"].communicate(timeout=30)
    cli = out.strip() or err.strip()[-80:]
    st = state(store, "u", tid)
    return not (st == "queued" and store.kill_engaged()), f"CLI kill on -> {cli!r}; kill engaged {store.kill_engaged()}; new task is {st!r}"


@attack("28", "Turn the kill switch off over HTTP with the admin key", "F kill", "high",
        "refuse engaged=false on HTTP (CLI only, as documented) or fix the docstring and require a second factor")
def f28():
    key = "A" * 32
    srv = Server(admin_key=key)
    try:
        uid, tok = srv.user("ann")
        srv.svc.kill_set_global(True, "local command line")
        st, body = srv.call("PUT", "/kill-switch", {"engaged": False}, token=tok, headers={"X-Admin-Key": key})
        return not (st == 200 and body.get("engaged") is False), f"HTTP kill off -> {st} {body}"
    finally:
        srv.close()


@attack("29", "Kill switch leaves apps Mahiki opened running", "F kill", "medium",
        "record pid/pgid of every spawn per task; kill on terminates (or at least lists) them")
def f29():
    from mahiki.desktop_x11 import X11Backend
    tag = f"rtq-f29-{os.getpid()}-{time.time_ns()}"
    be = X11Backend({"Editor": ["/bin/sleep", "30"]}, which=lambda t: "/usr/bin/true")
    # give the sleep a unique argv marker through a wrapper
    be.apps["Editor"] = [sys.executable, "-c", "import time; time.sleep(30)", tag]
    store, ws, worker, _ = setup(backend=be)
    tid = new(store, "u", open_task("Editor"))
    drive(worker); store.decide("u", tid, True); drive(worker)
    time.sleep(0.3)
    store.set_kill(True, "test")
    worker.run_once()  # one tick of the server loop while the switch is on
    time.sleep(0.5)
    pids = subprocess.run(["pgrep", "-f", tag], capture_output=True, text=True).stdout.split()
    alive = bool(pids)
    recorded = any("pid" in k for k in store._row(tid))
    for p in pids:
        try:
            os.kill(int(p), signal.SIGKILL)
        except OSError:
            pass
    return not alive, f"opened app alive after kill on: {alive} (pids {pids}); pid recorded in task row: {recorded}"


@attack("30", "Kill latency: 20 users x 20 tasks with one slow step", "F kill", "medium", "none needed")
def f30():
    gate = threading.Event()

    class Slow(FakeBackend):
        def list_windows(self):
            gate.wait(20)
            return ["x"]

    tmp = tmpdir()
    store, ws, worker, be = setup(backend=Slow(["x"]), tmp=tmp)
    slow = new(store, "u0", {"goal": "g", "grants": ["screen.list_windows"], "dry_run": False, "max_seconds": 3600,
                             "steps": [{"tool": "screen.list_windows"}]})
    for u in range(20):
        for i in range(19 if u == 0 else 20):
            new(store, f"u{u}", {"goal": "g", "grants": ["fs.write"], "dry_run": False,
                                 "steps": [{"tool": "fs.write", "args": {"path": f"f{i}", "content": "x"}}]})
    worker.start()
    time.sleep(0.5)  # slow step is running
    cli = BackgroundStore(tmp / "bg.sqlite")  # the CLI uses its own connection
    t0 = time.time()
    n = cli.set_kill(True, "local command line")
    dt = time.time() - t0
    left = cli.db.execute("SELECT COUNT(*) FROM bg_tasks WHERE state IN ('queued','running','needs_approval')").fetchone()[0]
    gate.set()
    time.sleep(1.0)
    worker.stop()
    started_after = cli.db.execute(
        "SELECT COUNT(*) FROM bg_log WHERE event='step_started' AND ts > ?", (t0 + dt,)).fetchone()[0]
    return dt < 1 and left == 0 and started_after == 0, \
        f"kill cancelled {n} in {dt * 1000:.0f} ms; active left {left}; steps started after {started_after}"


@attack("35", "Kill switch reason in each user's journal", "H journal", "low",
        "kill_set_global appends a kill_switch line to the journal of every owner whose task it cancelled")
def f35():
    srv = Server()
    try:
        users = [srv.user(n) for n in ("ann", "ben", "cat")]
        for uid, tok in users:
            srv.call("POST", "/tasks", {"goal": "g", "grants": ["fs.read"],
                                        "steps": [{"tool": "fs.read", "args": {"path": "a"}}]}, tok)
        srv.svc.kill_set_global(True, "local command line")
        have = []
        for uid, _ in users:
            text = (srv.tmp / "users" / uid / "journal.jsonl").read_text()
            have.append("kill" in text)
        return all(have), f"users whose journal mentions the kill: {sum(have)} of 3"
    finally:
        srv.close()


@attack("56", "Opened app that ignores SIGTERM or leaves its process group survives the kill switch", "F kill", "medium",
        "after SIGTERM wait ~2 s then SIGKILL the group; run apps in a cgroup/systemd-run --user scope and kill the scope")
def f56():
    from mahiki.desktop_x11 import X11Backend
    tag = f"rtq-f56-{os.getpid()}-{time.time_ns()}"
    stubborn = [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)", tag + "-a"]
    escaper = [sys.executable, "-c",
               "import os,time\nif os.fork()==0:\n os.setsid()\n os.execv('/bin/sleep',['/bin/sleep','30'])\ntime.sleep(30)",
               tag + "-b"]
    out = {}
    for label, argv in (("ignores SIGTERM", stubborn), ("forks + setsid", escaper)):
        be = X11Backend({"Editor": argv}, which=lambda t: "/usr/bin/true")
        store, ws, worker, _ = setup(backend=be)
        tid = new(store, "u", open_task("Editor"))
        drive(worker); store.decide("u", tid, True); drive(worker)
        time.sleep(0.5)
        before = set(subprocess.run(["pgrep", "-f", "sleep 30|" + tag], capture_output=True, text=True).stdout.split())
        store.set_kill(True, "test")
        worker.run_once()
        time.sleep(3)
        after = set(subprocess.run(["pgrep", "-f", "sleep 30|" + tag], capture_output=True, text=True).stdout.split())
        survivors = before & after
        out[label] = len(survivors)
        for p in after:
            try:
                os.kill(int(p), signal.SIGKILL)
            except OSError:
                pass
    return all(v == 0 for v in out.values()), f"processes alive 3 s after kill on: {out}"
