"""Proof: step_done() does not check the lease owner, so a step from a process that lost its lease
still advances the task that another process now runs (skips a step / double-runs one)."""
from q_common import setup, new

store, ws, worker, backend = setup()
tid = new(store, "alice", {"goal": "two writes", "steps": [
    {"tool": "fs.write", "args": {"path": "a.txt", "content": "1"}},
    {"tool": "fs.write", "args": {"path": "b.txt", "content": "2"}}], "grants": ["fs.write"], "dry_run": False})
assert store.mark_running(tid, "process-A")         # A starts step 1, then stalls past its lease
store.clock = lambda: 10**12                         # time passes: A's lease is long expired
store.recover()                                       # B (a restarted server) reclaims: back to queued
assert store.mark_running(tid, "process-B")          # B starts step 1 again
store.step_done(tid, 0.1, "fs.write", "a.txt", owner="process-A")  # A's stale completion lands (owner now required)
row = store._row(tid)
print("pos after A's stale step_done:", row["pos"], "lease_owner:", row["lease_owner"], "state:", row["state"])
print("FAIL (stale owner advanced the task)" if row["pos"] == 1 and row["state"] != "running" else "PASS")
