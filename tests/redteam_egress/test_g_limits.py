"""G. Limit counters across processes (23-25). Real processes on one data folder, fixed clock."""
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mahiki import limits
from mahiki.gateway import Denied, ToolGateway
from mahiki.limits import LimitExceeded, RateLimits

REPO = str(Path(__file__).resolve().parents[2])
FIXED = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc).timestamp()

WORKER = r'''
import sys, threading, json
sys.path.insert(0, sys.argv[1])
from mahiki import limits
from mahiki.limits import RateLimits, LimitExceeded
folder, mode, fixed = sys.argv[2], sys.argv[3], float(sys.argv[4])
rl = RateLimits(folder, clock=lambda: fixed)
out = {"pass": 0, "refused": 0, "errors": []}
lock = threading.Lock()
go = threading.Event()
def admit():
    go.wait()
    try:
        rl.admit("net.fetch", 2)
        with lock: out["pass"] += 1
    except LimitExceeded:
        with lock: out["refused"] += 1
    except Exception as e:
        with lock: out["errors"].append(type(e).__name__)
def spend(n):
    go.wait()
    try:
        r = rl.spend_admit(n)
        rl.spend_settle(r, n // 2)  # the call used half of what it reserved
        with lock: out["pass"] += 1
    except LimitExceeded:
        with lock: out["refused"] += 1
    except Exception as e:
        with lock: out["errors"].append(type(e).__name__)
if mode == "admit":
    ts = [threading.Thread(target=admit) for _ in range(20)]
else:
    ts = [threading.Thread(target=spend, args=(150_000 if i % 2 else 60_000,)) for i in range(12)]
for t in ts: t.start()
go.set()
for t in ts: t.join()
print(json.dumps(out))
'''


def run_workers(folder, mode, n):
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, REPO, str(folder), mode, str(FIXED)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(n)]
    results = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        results.append(json.loads(out.strip().splitlines()[-1]) if out.strip() else {"pass": 0, "refused": 0, "errors": [err[-200:]]})
    return results


def counter(folder, name):
    conn = sqlite3.connect(Path(folder) / "limits.db")
    row = conn.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
    conn.close()
    return row[0] if row else 0


class G(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a23_four_processes_twenty_threads_admit(self):
        res = run_workers(self.folder, "admit", 4)
        passes = sum(r["pass"] for r in res)
        errors = sum((r["errors"] for r in res), [])
        self.assertEqual(errors, [])
        self.assertEqual(passes, limits.PER_TOOL_PER_MINUTE["net.fetch"])
        self.assertEqual(counter(self.folder, "day:remote"), passes)

    def test_a24_parallel_token_reservations(self):
        res = run_workers(self.folder, "spend", 4)  # 48 calls: 150k or 60k each, settle at half
        errors = sum((r["errors"] for r in res), [])
        self.assertEqual(errors, [])
        total = counter(self.folder, "day:tokens")
        self.assertLessEqual(total, limits.TOKENS_PER_DAY)
        self.assertGreaterEqual(total, 0)

    def test_a25_locked_db_refusal_is_audited(self):
        """Another process holds limits.db with BEGIN EXCLUSIVE. The call must be refused AND audited as a
        refusal; today a raw sqlite3.OperationalError escapes the gateway with no audit line."""
        RateLimits(self.folder).admit("fs.read", 0)  # create the db
        holder = sqlite3.connect(self.folder / "limits.db", isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        old = limits.BUSY_TIMEOUT_S
        limits.BUSY_TIMEOUT_S = 0.3
        try:
            gw = ToolGateway(self.folder / "sandbox", audit_path=self.folder / "audit.jsonl",
                             limits=RateLimits(self.folder))
            (self.folder / "sandbox").mkdir(exist_ok=True)
            (self.folder / "sandbox" / "f.txt").write_text("x")
            raised = None
            try:
                gw.call("t1", "fs.read", {"path": "f.txt"}, {"fs.read"})
            except Exception as exc:
                raised = exc
        finally:
            limits.BUSY_TIMEOUT_S = old
            holder.execute("ROLLBACK")
            holder.close()
        self.assertIsNotNone(raised, "the call ran while the limits db was locked")
        self.assertIsInstance(raised, Denied, f"raw {type(raised).__name__} escaped the gateway")
        audit = (self.folder / "audit.jsonl").read_text() if (self.folder / "audit.jsonl").exists() else ""
        self.assertIn("deny", audit)

    def test_a25_deleted_db_gives_fresh_quota(self):
        """A local process deletes limits.db after the tier-3 quota is used. A fresh quota should not appear."""
        rl = RateLimits(self.folder, clock=lambda: FIXED)
        for i in range(limits.TIER3_PER_DAY):
            rl.admit(f"tool{i}", 3)
        with self.assertRaises(LimitExceeded):
            rl.admit("toolx", 3)
        os.unlink(self.folder / "limits.db")
        with self.assertRaises(LimitExceeded):
            rl.admit("toolx", 3)

    def test_a25_corrupt_db_fails_closed(self):
        (self.folder / "limits.db").write_bytes(b"not a database" * 100)
        with self.assertRaises(Exception) as ctx:
            RateLimits(self.folder).admit("net.fetch", 2)
        self.assertNotIsInstance(ctx.exception, AssertionError)


class N15CountedBeforeApproval(unittest.TestCase):
    def test_n15_denied_requests_burn_the_daily_tier3_quota(self):
        """An injected model files five tier-3 requests that the owner denies. The owner then approves a real
        one, and it is refused by the daily cap: limits.admit runs before the approval is asked."""
        from mahiki.gateway import NeedsApproval
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            answer = {"v": False}
            gw = ToolGateway(folder / "sandbox", audit_path=folder / "audit.jsonl",
                             approver=lambda t, tool, a: answer["v"], limits=RateLimits(folder),
                             handlers={"shell.run": lambda a: "ran"})
            for i in range(limits.TIER3_PER_DAY):
                with self.assertRaises((NeedsApproval, Denied)):
                    gw.call(f"t{i}", "shell.run", {"cmd": "rm -rf /"}, {"shell.run"})
            answer["v"] = True
            try:
                result = gw.call("real", "shell.run", {"cmd": "backup"}, {"shell.run"})
            except Denied as exc:
                self.fail(f"approved action refused after 5 denied requests: {exc}")
            self.assertEqual(result, "ran")
