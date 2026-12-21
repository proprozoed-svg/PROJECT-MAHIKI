"""Proof: the worker waits for one user's slow step, so every other user's task waits too.

run_once() -> _run_step() joins the step thread until it ends or max_seconds runs out (up to 3600 s).
A read_tree on a hung accessibility bus, or any slow handler, blocks the whole queue."""
import threading, time
from q_common import setup, new
from mahiki.desktop import FakeBackend

class SlowBackend(FakeBackend):
    def list_windows(self):
        time.sleep(3)          # stands for a hung D-Bus / X server call
        return ["slow"]

store, ws, worker, backend = setup(SlowBackend())
slow = new(store, "mallory", {"goal": "slow", "steps": [{"tool": "screen.list_windows"}],
                              "grants": ["screen.list_windows"], "dry_run": False, "max_seconds": 3600})
fast = new(store, "alice", {"goal": "write", "steps": [{"tool": "fs.write", "args": {"path": "a.txt", "content": "x"}}],
                            "grants": ["fs.write"], "dry_run": False})
worker.start()
t0 = time.time()
while store.get("alice", fast)["state"] != "done" and time.time() - t0 < 10:
    time.sleep(0.05)
worker.stop()
waited = time.time() - t0
print(f"alice's 1-step task waited {waited:.1f}s behind mallory's step")
print("FAIL (head-of-line blocking across users)" if waited > 2.5 else "PASS")
