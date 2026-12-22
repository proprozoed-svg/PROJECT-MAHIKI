import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_guard import cli  # noqa: E402

BLOCKED = ["rm -f -r x", "rm -v -rf x", "rm x -rf", "git switch -f main", "git switch --discard-changes main",
           "git branch -D f", "git push origin +main", "git restore --staged --worktree f",
           "git checkout HEAD -- f", "git reset \\\n --hard", "git push --force-with-lease -f",
           "sleep 1 & git reset --hard"]
ALLOWED = ["rm x", "rm my-report.txt", "git push --force-with-lease", "git restore --staged f",
           "git switch main", "git branch -d f", "git checkout main", "echo a 2>&1"]


class RuleTest(unittest.TestCase):
    def test_blocked(self):
        for command in BLOCKED:
            self.assertFalse(cli.check(command).allowed, command)

    def test_allowed(self):
        for command in ALLOWED:
            self.assertTrue(cli.check(command).allowed, command)


class HookNeverFailsOpenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "a"],
                     ["config", "core.autocrlf", "false"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        (self.repo / "f").write_bytes(b"a\n")
        subprocess.run(["git", "add", "f"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "a"], cwd=self.repo, check=True)

    def hook(self):
        event = {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}, "cwd": str(self.repo)}
        with mock.patch("sys.stdin", io.StringIO(json.dumps(event))), redirect_stderr(io.StringIO()):
            return cli.main(["hook"])

    def test_non_utf8_change_is_blocked_and_restorable(self):
        (self.repo / "f").write_bytes(b"caf\xe9\n")
        self.assertEqual(self.hook(), 2)
        subprocess.run(["git", "checkout", "-q", "--", "f"], cwd=self.repo, check=True)
        cli.restore(self.repo, "blocked")
        self.assertEqual((self.repo / "f").read_bytes(), b"caf\xe9\n")

    @unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
    def test_link_out_of_the_folder_is_skipped(self):
        os.symlink(__file__, self.repo / "link")
        self.assertEqual(self.hook(), 2)
        saved = cli.backup(self.repo)
        self.assertFalse((saved / "untracked" / "link").exists())

    def test_blocks_even_when_saving_fails(self):
        with mock.patch.object(cli, "snapshot", side_effect=ValueError), \
                mock.patch.object(cli, "backup", side_effect=ValueError):
            self.assertEqual(self.hook(), 2)


if __name__ == "__main__":
    unittest.main()
