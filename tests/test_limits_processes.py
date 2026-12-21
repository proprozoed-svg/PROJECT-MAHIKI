"""Limit counters shared across processes, and one tier-3 total per user. Two real processes,
one data folder, a fixed clock so the minute and day windows cannot move during the test."""
import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mahiki.limits import LimitExceeded, RateLimits

REPO = str(Path(__file__).resolve().parent.parent)
FIXED = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc).timestamp()

WORKER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from mahiki import limits
from mahiki.limits import RateLimits, LimitExceeded
folder, mode, fixed = sys.argv[2], sys.argv[3], float(sys.argv[4])
rl = RateLimits(folder, clock=lambda: fixed)
allowed = 0
if mode == "tier3":
    for i in range(40):
        try:
            rl.admit("shell.run" if i % 2 == 0 else "fs.delete", 3)
            allowed += 1
        except LimitExceeded:
            pass
elif mode == "remote":
    for _ in range(40):
        try:
            rl.admit("net.fetch", 2)
            allowed += 1
        except LimitExceeded:
            pass
elif mode == "tokens":
    limits.TOKENS_PER_DAY = 100
    for _ in range(40):
        try:
            rl.spend_admit(40)
            allowed += 1
        except LimitExceeded:
            pass
print(allowed)
'''


def run_two(folder: Path, mode: str) -> int:
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, REPO, str(folder), mode, str(FIXED)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    total = 0
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        if proc.returncode != 0:
            raise AssertionError(f"worker failed: {err}")
        total += int(out.strip())
    return total


class SharedAcrossProcessesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tier3_daily_total_holds_across_two_processes(self):
        self.assertEqual(run_two(self.folder, "tier3"), 5, "5 irreversible requests a day in total, across both processes")

    def test_remote_daily_cap_and_minute_limit_hold_across_two_processes(self):
        # Every call is a net.fetch (tier 2): the per-minute limit of 6 is the binding one here.
        self.assertEqual(run_two(self.folder, "remote"), 6)

    def test_token_cap_holds_across_two_processes(self):
        self.assertEqual(run_two(self.folder, "tokens"), 2, "cap 100 with 40 per call admits exactly two")

    def test_counters_live_in_sqlite_not_a_json_file(self):
        run_two(self.folder, "tier3")
        self.assertTrue((self.folder / "limits.db").is_file())
        self.assertFalse((self.folder / "limits.json").exists())


class TierThreeTotalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.rl = RateLimits(self.folder, clock=lambda: FIXED)

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_total_across_all_tier3_tools(self):
        for tool in ("shell.run", "shell.run", "fs.delete", "email.send", "pkg.install"):
            self.rl.admit(tool, 3)
        for tool in ("secret.read", "fs.delete", "shell.run"):
            with self.assertRaisesRegex(LimitExceeded, "5 requests per day in total"):
                self.rl.admit(tool, 3)

    def test_tier3_refusal_does_not_block_lower_tiers(self):
        for _ in range(5):
            self.rl.admit("fs.delete", 3)
        self.rl.admit("fs.read", 0)  # reads are not irreversible and keep working


if __name__ == "__main__":
    unittest.main()
