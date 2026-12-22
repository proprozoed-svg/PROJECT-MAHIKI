"""Every command quoted in docs/OPERATIONS.md must exist and parse: each one runs with --help."""
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "OPERATIONS.md"
FENCE = re.compile(r"^```")


def quoted_commands() -> list[list[str]]:
    """Each line inside a code block that starts with `python3 -m mahiki`, split like a shell would."""
    commands: list[list[str]] = []
    inside = False
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            inside = not inside
            continue
        if inside and line.startswith("python3 -m mahiki "):
            commands.append(shlex.split(line)[3:])  # drop: python3 -m mahiki
    return commands


class OperationsDocTests(unittest.TestCase):
    def test_the_guide_quotes_a_useful_set_of_commands(self):
        commands = quoted_commands()
        subs = {c[0] for c in commands if c}
        for needed in ("adduser", "serve", "backup", "restore", "reset-key", "export", "kill", "schedule-backup"):
            self.assertIn(needed, subs)
        self.assertGreaterEqual(len(commands), 10)

    def test_every_quoted_command_parses_with_help(self):
        for args in quoted_commands():
            with self.subTest(command=" ".join(args)):
                result = subprocess.run(
                    [sys.executable, "-m", "mahiki", *args, "--help"],
                    cwd=ROOT, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)

    def test_no_command_is_claimed_that_the_cli_lacks(self):
        known = set(re.findall(r'add_parser\("([a-z-]+)"', (ROOT / "mahiki" / "__main__.py").read_text()))
        for args in quoted_commands():
            self.assertIn(args[0], known, f"not a command: {args[0]}")


if __name__ == "__main__":
    unittest.main()
