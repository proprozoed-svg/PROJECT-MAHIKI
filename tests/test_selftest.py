"""`python -m mahiki selftest`: 20 probes, each PASS or FAIL, all passing on a clean tree."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from mahiki import selftest

ROOT = Path(__file__).resolve().parent.parent


class SelfTestTests(unittest.TestCase):
    def test_there_are_twenty_probes(self):
        self.assertEqual(len(selftest.PROBES), 20)

    def test_all_probes_pass_on_a_clean_tree(self):
        lines: list[str] = []
        self.assertEqual(selftest.run(out=lines.append), 0, "\n".join(lines))
        self.assertEqual(lines[-1], "20 of 20 passed")
        self.assertFalse([line for line in lines if line.startswith("FAIL")])

    def test_a_broken_probe_reports_fail_and_exits_nonzero(self):
        original = selftest.PROBES[0]

        def broken(d):
            raise AssertionError("simulated regression")

        selftest.PROBES[0] = ("broken", broken)
        try:
            lines: list[str] = []
            self.assertEqual(selftest.run(out=lines.append), 1)
            self.assertIn("FAIL  broken: AssertionError: simulated regression", lines)
            self.assertEqual(lines[-1], "19 of 20 passed")
        finally:
            selftest.PROBES[0] = original

    def test_cli_prints_pass_lines_and_exits_zero(self):
        out = subprocess.run([sys.executable, "-m", "mahiki", "selftest"], cwd=ROOT,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(out.stdout.count("PASS  "), 20)
        self.assertIn("20 of 20 passed", out.stdout)


if __name__ == "__main__":
    unittest.main()
