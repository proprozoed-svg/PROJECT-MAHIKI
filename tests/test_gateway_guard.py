"""The destructive-command guard lives in ToolGateway. It must hold with no hooks, with an
allow-everything hook, and even when the owner approves."""
import tempfile
import unittest
from pathlib import Path

from mahiki.gateway import Denied, NeedsApproval, ToolGateway, destructive_reason

ALLOW_ALL = lambda task_id, tool, args: None  # the D5 case: a hook that says yes to everything
ALLOWED = frozenset({"shell.run", "fs.write", "fs.delete"})


class DestructiveGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ran = []

    def tearDown(self):
        self.tmp.cleanup()

    def gateway(self, hooks=None, approve=True):
        return ToolGateway(self.root / "sandbox", handlers={"shell.run": lambda a: self.ran.append(a) or "ran"},
                           hooks=hooks or [], approver=(lambda *a: True) if approve else None)

    def assertRefused(self, gw, command):
        with self.assertRaises(Denied) as ctx:
            gw.call("t1", "shell.run", {"command": command}, ALLOWED)
        self.assertNotIsInstance(ctx.exception, NeedsApproval)  # refused outright, not asked
        self.assertEqual(self.ran, [])

    def test_plain_deletes_are_refused_even_with_an_approval(self):
        gw = self.gateway()
        for command in ["rm -rf ~", "rmdir build", "del /s C:\\data", "shred secret.txt", "dd if=/dev/zero of=/dev/sda"]:
            self.assertRefused(gw, command)

    def test_interpreter_one_liners_are_refused(self):  # D6
        gw = self.gateway()
        for command in ["python3 -c \"import shutil,os;shutil.rmtree(os.path.expanduser('~'))\"",
                        "perl -e 'use File::Path; rmtree($ENV{HOME})'",
                        "node -e \"require('fs').rmSync(require('os').homedir(),{recursive:true})\"",
                        "python3 -c 'print(1)'"]:
            self.assertRefused(gw, command)

    def test_find_git_and_expansion_tricks_are_refused(self):  # D6
        gw = self.gateway()
        for command in ["find . -exec rm {} ;", "find . -delete", "git clean -fdx", "git reset --hard",
                        "echo $(cat list)", "r\"m\" -rf x"]:
            self.assertRefused(gw, command)

    def test_an_allow_everything_hook_does_not_lift_it(self):  # D5
        gw = self.gateway(hooks=[ALLOW_ALL])
        self.assertRefused(gw, "rm -rf ~")

    def test_harmless_commands_still_reach_approval_and_the_handler(self):
        self.assertIsNone(destructive_reason("shell.run", {"command": "ls -la"}))
        self.gateway().call("t1", "shell.run", {"command": "git status"}, ALLOWED)
        self.assertEqual(self.ran, [{"command": "git status"}])

    def test_without_approval_a_harmless_shell_call_is_asked_not_run(self):
        gw = self.gateway(approve=False)
        with self.assertRaises(NeedsApproval):
            gw.call("t1", "shell.run", {"command": "ls"}, ALLOWED)
        self.assertEqual(self.ran, [])

    def test_the_guard_does_not_touch_sandbox_writes(self):
        gw = self.gateway()
        gw.call("t1", "fs.write", {"path": "notes/rm-plan.txt", "content": "the rm plan"}, ALLOWED)
        self.assertEqual((self.root / "sandbox" / "notes" / "rm-plan.txt").read_text(), "the rm plan")


if __name__ == "__main__":
    unittest.main()
