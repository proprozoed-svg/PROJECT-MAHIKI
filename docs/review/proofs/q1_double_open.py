"""Proof: one approval of app.open opens the app twice when the journal write after the spawn fails.

app_open() spawns, then writes the 'opened' journal line. If that write raises (disk full, head.tmp race),
the gateway treats it as a failed action, gives the approval back (on_release), the step is retried,
and the same approval opens the app again."""
from q_common import setup, new
from mahiki.journal import Journal

store, ws, worker, backend = setup()
tid = new(store, "alice", {"goal": "open editor", "steps": [{"tool": "app.open", "args": {"name": "Editor"}}],
                           "grants": ["app.open"], "app_scope": ["Editor"], "dry_run": False, "max_retries": 2})
worker.run_once()                                  # asks for approval
assert store.get("alice", tid)["state"] == "needs_approval"
store.decide("alice", tid, True)                   # the human approves ONE open

calls = {"n": 0}
orig = Journal.append
def flaky(self, who, event, **f):
    if event == "desktop_open" and f.get("decision") == "opened" and calls["n"] == 0:
        calls["n"] += 1
        raise OSError("disk full")
    return orig(self, who, event, **f)
Journal.append = flaky
for _ in range(4):
    worker.run_once()
Journal.append = orig
print("opened:", backend.opened, "state:", store.get("alice", tid)["state"])
print("FAIL (double open on one approval)" if len(backend.opened) > 1 else "PASS")
