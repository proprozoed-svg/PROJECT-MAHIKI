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

from agent_guard import cli as guard


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class CheckRules(unittest.TestCase):
    def blocked(self, cmd, rule):
        v = guard.check(cmd)
        self.assertFalse(v.allowed, cmd)
        self.assertEqual(v.rule, rule, cmd)

    def test_destructive_commands_blocked(self):
        self.blocked("git reset --hard HEAD~1", "git-reset-hard")
        self.blocked("git restore Biblio/ref.bib", "git-restore")
        self.blocked("git checkout -- src/app.py", "git-checkout-discard")
        self.blocked("git checkout .", "git-checkout-discard")
        self.blocked("git clean -fd", "git-clean")
        self.blocked("git stash drop", "git-stash-drop")
        self.blocked("git push origin main --force", "git-force-push")
        self.blocked("rm -rf build", "rm-recursive")
        self.blocked("rm -r data", "rm-recursive")
        self.blocked("cd repo && rm -rf .", "rm-recursive")
        self.blocked("find . -name '*.tmp' -delete", "find-delete")

    def test_safe_commands_allowed(self):
        for cmd in ["git status", "git diff", "git restore --staged a.py", "git checkout -b feat",
                    "git push origin feat", "git push --force-with-lease", "rm notes.txt",
                    "ls -la", "pytest -q", "git clean -n", "git reset --soft HEAD~1"]:
            self.assertTrue(guard.check(cmd).allowed, cmd)

    def test_allow_env_opt_in(self):
        with mock.patch.dict(os.environ, {guard.ALLOW_ENV: "rm-recursive"}):
            self.assertTrue(guard.check("rm -rf build").allowed)
            self.assertFalse(guard.check("git reset --hard").allowed)


class SnapshotRestore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "a.py").write_text("print(1)\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_keeps_uncommitted_work_and_restores_it(self):
        (self.repo / "a.py").write_text("print('mine, uncommitted')\n")
        (self.repo / "new_notes.md").write_text("draft notes\n")
        snap = guard.snapshot(self.repo, "before-task")
        self.assertTrue((snap / "meta.json").exists())

        # Simulate the destructive step the agent might take.
        git(self.repo, "reset", "-q", "--hard")
        (self.repo / "new_notes.md").unlink()
        self.assertEqual((self.repo / "a.py").read_text(), "print(1)\n")

        guard.restore(self.repo, None)
        self.assertEqual((self.repo / "a.py").read_text(), "print('mine, uncommitted')\n")
        self.assertEqual((self.repo / "new_notes.md").read_text(), "draft notes\n")

    def test_restore_never_overwrites_existing_untracked_file(self):
        (self.repo / "new.txt").write_text("old\n")
        guard.snapshot(self.repo)
        (self.repo / "new.txt").write_text("newer\n")
        guard.restore(self.repo, None)
        self.assertEqual((self.repo / "new.txt").read_text(), "newer\n")
        guard.restore(self.repo, None, force=True)
        self.assertEqual((self.repo / "new.txt").read_text(), "old\n")

    def test_snapshot_lives_inside_git_dir_not_worktree(self):
        guard.snapshot(self.repo)
        status = git(self.repo, "status", "--porcelain")
        self.assertEqual(status.strip(), "")

    def test_snapshot_outside_git_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                guard.snapshot(Path(d))


class Hook(unittest.TestCase):
    def run_hook(self, payload_text):
        err = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(payload_text)), redirect_stderr(err):
            code = guard.main(["hook"])
        return code, err.getvalue()

    def test_blocks_destructive_bash_with_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            payload = json.dumps({"tool_name": "Bash", "cwd": d,
                                  "tool_input": {"command": "git reset --hard"}})
            code, err = self.run_hook(payload)
        self.assertEqual(code, 2)
        self.assertIn("git-reset-hard", err)

    def test_allows_normal_and_non_bash_and_bad_json(self):
        self.assertEqual(self.run_hook(json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "ls"}}))[0], 0)
        self.assertEqual(self.run_hook(json.dumps(
            {"tool_name": "Edit", "tool_input": {"file_path": "x"}}))[0], 0)
        self.assertEqual(self.run_hook("not json")[0], 0)


if __name__ == "__main__":
    unittest.main()
