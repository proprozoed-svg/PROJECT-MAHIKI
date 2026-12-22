"""The queue self-test runs end to end in a temp folder and reports PASS."""
import io
import unittest
from contextlib import redirect_stdout

from mahiki.queue_selftest import run_selftest


class SelfTest(unittest.TestCase):
    def test_selftest_passes_and_prints_a_verdict(self) -> None:
        lines: list[str] = []
        ok = run_selftest(out=lines.append, timeout=60)
        self.assertTrue(ok, "\n".join(lines))
        self.assertEqual(lines[-1], "PASS: selftest")
        self.assertTrue(all(l.startswith(("PASS", "FAIL", "Created", "Stop", "Kill", "Run")) for l in lines))

    def test_cli_exit_code(self) -> None:
        from mahiki.__main__ import main

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["task", "selftest"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("PASS: selftest", out.getvalue())


if __name__ == "__main__":
    unittest.main()
