import unittest

from agent_guard.cli import check


class GitGlobalOptionsTest(unittest.TestCase):
    """git global options between 'git' and the subcommand must not bypass the rules."""

    def test_blocked_with_global_options(self):
        cases = {
            "git -C repo reset --hard": "git-reset-hard",
            "git --git-dir=.git -C repo clean -fd": "git-clean",
            "git -c core.x=1 restore src/a.py": "git-restore",
            "git --no-pager stash drop": "git-stash-drop",
            "git -C repo push --force origin main": "git-force-push",
        }
        for cmd, rule in cases.items():
            with self.subTest(cmd=cmd):
                self.assertFalse(check(cmd).allowed)
                self.assertEqual(check(cmd).rule, rule)

    def test_safe_git_still_allowed(self):
        for cmd in ["git -C repo status", "git -C repo restore --staged a.py",
                    "git push --force-with-lease origin main", "git log --oneline"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(check(cmd).allowed)


if __name__ == "__main__":
    unittest.main()
