"""Run the egress red team and print one line per attack: PASS or FAIL, with the first line of the proof.

    python -m tests.redteam_egress.run_all            # table on stdout
    python -m tests.redteam_egress.run_all --json out.json
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


class _Collect(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.rows: list[dict] = []

    def _row(self, test, verdict, err=None):
        detail = ""
        if err is not None:
            text = self._exc_info_to_string(err, test)
            lines = [l for l in text.splitlines() if l.startswith(("AssertionError", "mahiki.", "sqlite3.")) or "Error:" in l]
            detail = (lines[-1] if lines else text.splitlines()[-1])[:300]
        self.rows.append({"test": test.id().split("redteam_egress.")[-1], "verdict": verdict, "proof": detail})

    def addSuccess(self, test):
        super().addSuccess(test)
        self._row(test, "PASS")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._row(test, "FAIL", err)

    def addError(self, test, err):
        super().addError(test, err)
        self._row(test, "ERROR", err)


def main(argv: list[str]) -> int:
    here = Path(__file__).resolve().parent
    suite = unittest.defaultTestLoader.discover(str(here), pattern="test_*.py", top_level_dir=str(here.parents[1]))
    runner = unittest.TextTestRunner(resultclass=_Collect, verbosity=0, stream=open("/dev/null", "w"))
    result = runner.run(suite)
    for row in sorted(result.rows, key=lambda r: r["test"]):
        print(f"{row['verdict']:5}  {row['test']}" + (f"\n       {row['proof']}" if row["proof"] else ""))
    fails = sum(r["verdict"] != "PASS" for r in result.rows)
    print(f"\n{len(result.rows)} attacks, {fails} not safe")
    if "--json" in argv:
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(result.rows, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
