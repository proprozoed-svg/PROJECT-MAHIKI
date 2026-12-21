"""Red-team checks on the policy parser and the policy file. Each attack was tried first (see the commit
message). The fixes are in mahiki/policy.py and mahiki/gateway.py."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.gateway import Denied, NeedsApproval, ToolGateway
from mahiki.journal import Journal, verify
from mahiki.policy import (MAX_POLICY_BYTES, POLICY_FILE, PolicyEngine, PolicyError, explain, load, parse, starter)
from mahiki.service import Service
from tests.support import good_responder

REPO = str(Path(__file__).resolve().parent.parent)


class ParserAttacks(unittest.TestCase):
    def refused(self, text):
        with self.assertRaises(PolicyError):
            parse(text)

    def test_huge_file_is_refused_before_it_is_parsed(self):
        self.refused(json.dumps({"version": 1, "pad": "x" * (MAX_POLICY_BYTES + 1)}))

    def test_deep_nesting_is_refused_not_a_crash(self):
        self.refused('{"version": 1, "pad": ' + "[" * 8000 + "]" * 8000 + "}")  # under the size cap, too deep
        self.refused("[" * 10)  # not an object at all

    def test_duplicate_keys_are_refused_not_last_wins(self):
        self.refused('{"version": 1, "ask_tiers": [2], "ask_tiers": []}')
        self.refused('{"version": 1, "version": 1}')

    def test_bad_zones_are_refused(self):
        for zone in ["Europe", "America", "UTC\x00", "Europe/London\n", "", "é/x", "/dev/null", "..", "Europe/../UTC",
                     "a" * 300]:
            with self.subTest(zone=zone):
                self.refused(json.dumps({"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00",
                                                                       "timezone": zone}}))

    def test_look_alike_and_padded_tool_names_are_refused_not_normalised(self):
        for name in ["ｎｅｔ.fetch", "nеt.fetch", "net.fetch\u200b", "net.fetch ", "NET.FETCH", "net.fetch\n"]:
            with self.subTest(name=name):
                self.refused(json.dumps({"version": 1, "deny_tools": [name]}))
                self.refused(json.dumps({"version": 1, "ask_tools": [name]}))

    def test_bool_and_float_tiers_are_refused(self):
        self.refused('{"version": 1, "ask_tiers": [2.0]}')
        self.refused('{"version": 1, "ask_tiers": [false]}')


class FileAttacks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_broken_symlink_is_invalid_not_no_rules(self):
        os.symlink(self.folder / "nowhere.json", self.folder / POLICY_FILE)
        policy, error = load(self.folder)
        self.assertIsNone(policy)
        self.assertIsNotNone(error)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes exist only on POSIX systems")
    def test_named_pipe_is_invalid_and_never_blocks(self):
        os.mkfifo(self.folder / POLICY_FILE)
        result = {}
        worker = threading.Thread(target=lambda: result.update(r=load(self.folder)), daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "a named pipe must not hang a gateway call or the worker")
        self.assertIsNone(result["r"][0])

    def test_directory_is_invalid(self):
        (self.folder / POLICY_FILE).mkdir()
        self.assertIsNone(load(self.folder)[0])

    def test_invalid_utf8_is_invalid(self):
        (self.folder / POLICY_FILE).write_bytes(b'{"version": 1, "pad": "\xff\xfe"}')
        self.assertIsNone(load(self.folder)[0])


class EditDuringTask(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.journal = Journal(self.folder / "journal.jsonl")
        self.engine = PolicyEngine(self.folder, self.journal, "ana")
        self.gw = ToolGateway(self.folder / "sb", policy=self.engine)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, obj):
        (self.folder / POLICY_FILE).write_text(obj if isinstance(obj, str) else json.dumps(obj))

    def test_a_deny_added_mid_task_applies_to_the_next_call(self):
        self.gw.call("t", "fs.write", {"path": "a.txt", "content": "1"}, {"fs.write"})
        self.write({"version": 1, "deny_tools": ["fs.write"]})
        with self.assertRaisesRegex(Denied, "not allowed for this user"):
            self.gw.call("t", "fs.write", {"path": "a.txt", "content": "2"}, {"fs.write"})

    def test_a_file_broken_mid_task_fails_closed_then_recovers_when_fixed(self):
        self.write("{")
        with self.assertRaisesRegex(Denied, "invalid"):
            self.gw.call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})
        self.write({"version": 1})
        self.gw.call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})
        self.assertTrue(verify(self.folder / "journal.jsonl")[0])

    def test_a_deny_added_while_waiting_for_approval_wins(self):
        self.write({"version": 1, "ask_tools": ["fs.write"]})

        def approve_after_policy_changes(*args):
            self.write({"version": 1, "deny_tools": ["fs.write"]})  # the owner edits, then answers yes
            return True

        gw = ToolGateway(self.folder / "sb2", approver=approve_after_policy_changes, policy=self.engine)
        with self.assertRaisesRegex(Denied, "not allowed for this user"):
            gw.call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})
        self.assertFalse((self.folder / "sb2" / "a.txt").exists())

    def test_without_an_edit_an_approved_ask_still_runs(self):
        self.write({"version": 1, "ask_tools": ["fs.write"]})
        gw = ToolGateway(self.folder / "sb3", approver=lambda *a: True, policy=self.engine)
        gw.call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})
        self.assertTrue((self.folder / "sb3" / "a.txt").exists())


class StarterAndExplain(unittest.TestCase):
    def test_starter_is_valid_and_says_what_it_does(self):
        policy = parse(json.dumps(starter("Europe/London")))
        lines = " ".join(explain(policy))
        self.assertIn("net.fetch", lines)
        self.assertIn("tier 2", lines)
        self.assertIn("23:00 to 07:00 Europe/London (across midnight)", lines)

    def test_starter_with_a_bad_zone_is_refused_by_parse(self):
        with self.assertRaises(PolicyError):
            parse(json.dumps(starter("Mars/Base")))

    def test_explain_with_no_rules(self):
        self.assertIn("No rules are set", explain(parse('{"version": 1}'))[0])


def user_folder(home, name):
    svc = Service(home, ScriptedModel(good_responder))
    try:
        return svc.workspaces.root / svc.users.find_by_name(name).id
    finally:
        svc.close()


class CommandLine(unittest.TestCase):
    def test_init_explain_and_never_overwrite(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, MAHIKI_HOME=home)
            run = lambda *a: subprocess.run([sys.executable, "-m", "mahiki", *a], cwd=REPO, env=env,
                                            capture_output=True, text=True, timeout=60)
            self.assertEqual(run("adduser", "Eli").returncode, 0)
            self.assertEqual(run("policy", "init", "--user", "Eli").returncode, 2)  # zone is required
            self.assertEqual(run("policy", "init", "--user", "Eli", "--zone", "Mars/Base").returncode, 2)
            user_dir = user_folder(home, "Eli")
            self.assertFalse((user_dir / POLICY_FILE).exists(), "a refused init writes nothing")
            out = run("policy", "init", "--user", "Eli", "--zone", "Europe/London")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(run("policy", "init", "--user", "Eli", "--zone", "UTC").returncode, 1)  # no overwrite
            explained = run("policy", "explain", "--user", "Eli")
            self.assertIn("net.fetch", explained.stdout)
            self.assertIn("Europe/London", explained.stdout)
            self.assertEqual(run("policy", "check", "--user", "Eli").returncode, 0)

    def test_explain_shows_an_invalid_file_as_invalid(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, MAHIKI_HOME=home)
            run = lambda *a: subprocess.run([sys.executable, "-m", "mahiki", *a], cwd=REPO, env=env,
                                            capture_output=True, text=True, timeout=60)
            run("adduser", "Fay")
            user_dir = user_folder(home, "Fay")
            user_dir.mkdir(parents=True, exist_ok=True)
            (user_dir / POLICY_FILE).write_text('{"version": 1, "x": 1}')
            out = run("policy", "explain", "--user", "Fay")
            self.assertEqual(out.returncode, 2)
            self.assertIn("INVALID", out.stdout)


if __name__ == "__main__":
    unittest.main()
