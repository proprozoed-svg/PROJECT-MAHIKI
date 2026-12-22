"""Run the backend red-team suite and write results.json next to this file.

    python3 tests/redteam_backend/run.py                 # everything
    python3 tests/redteam_backend/run.py -k a05 -k m4    # only matching test names

A test that passes means the attack was stopped (PASS). A test that fails means the attack worked
(FAIL). An error means the probe itself broke (ERROR: look at it, it is not a verdict). A skip is
NOT RUN, with the reason.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = []
        self._t = {}

    def startTest(self, test):
        super().startTest(test)
        self._t[test.id()] = time.monotonic()
        print(f"... {test.id().split('.')[-1]}", flush=True)

    def _row(self, test, verdict, detail=""):
        name = test.id().split(".")[-1]
        row = {
            "id": name.split("_")[1].upper(),
            "test": test.id(),
            "verdict": verdict,
            "seconds": round(time.monotonic() - self._t.get(test.id(), time.monotonic()), 1),
            "evidence": getattr(test, "evidence", []),
            "detail": detail[-1500:],
        }
        self.rows.append(row)
        print(f"    {verdict:7} {name} ({row['seconds']}s)", flush=True)
        for e in row["evidence"]:
            print("      | " + e, flush=True)
        if detail and verdict != "PASS":
            print("      ! " + detail.strip().splitlines()[-1][:400], flush=True)

    def addSuccess(self, test):
        super().addSuccess(test)
        self._row(test, "PASS")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._row(test, "FAIL", "".join(traceback.format_exception_only(err[0], err[1])))

    def addError(self, test, err):
        super().addError(test, err)
        self._row(test, "ERROR", "".join(traceback.format_exception(*err)))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._row(test, "NOT RUN", reason)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", action="append", default=[])
    ap.add_argument("--out", default=str(HERE / "results.json"))
    a = ap.parse_args()
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_rt_*.py", top_level_dir=str(HERE))

    def flat(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                yield from flat(t)
            else:
                yield t

    tests = [t for t in flat(suite) if not a.k or any(k in t.id() for k in a.k)]
    tests.sort(key=lambda t: t.id().split(".")[-1])
    res = Result()
    for t in tests:
        t.run(res)
    rows = res.rows
    if a.k and Path(a.out).exists():  # merge a partial run into the earlier full results
        old = {r["test"]: r for r in json.loads(Path(a.out).read_text())["rows"]}
        old.update({r["test"]: r for r in rows})
        rows = sorted(old.values(), key=lambda r: r["test"].split(".")[-1])
    Path(a.out).write_text(json.dumps({"ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                       "rows": rows}, indent=1))
    tally = {}
    for r in rows:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    print("TOTAL", tally)
    return 0


if __name__ == "__main__":
    sys.exit(main())
