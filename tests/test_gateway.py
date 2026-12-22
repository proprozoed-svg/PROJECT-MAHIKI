import os
import tempfile
import unittest
from pathlib import Path

from mahiki.gateway import Denied, ToolGateway


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.spied = []
        self.handlers = {"shell.run": lambda args: self.spied.append(args) or "ran"}
        self.gw = ToolGateway(self.root / "sandbox", audit_path=self.root / "audit.jsonl", handlers=self.handlers)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_inside_sandbox_works(self):
        self.gw.call("t1", "fs.write", {"path": "a/b.py", "content": "x = 1\n"}, frozenset({"fs.write"}))
        self.assertEqual((self.gw.sandbox / "a" / "b.py").read_text(), "x = 1\n")

    def test_tool_not_on_allow_list_is_denied(self):
        with self.assertRaises(Denied):
            self.gw.call("t1", "fs.write", {"path": "a.py", "content": ""}, frozenset())

    def test_unknown_tool_is_denied(self):
        with self.assertRaises(Denied):
            self.gw.call("t1", "rm.everything", {}, frozenset({"rm.everything"}))

    def test_path_escapes_are_denied(self):
        for bad in ["../x.py", "/tmp/x.py", "a/../../x.py", "", "x\x00.py"]:
            with self.subTest(path=bad), self.assertRaises(Denied):
                self.gw.call("t1", "fs.write", {"path": bad, "content": "x"}, frozenset({"fs.write"}))
        self.assertFalse((self.root / "x.py").exists())

    def test_symlink_escape_is_denied(self):
        os.symlink(self.root, self.gw.sandbox / "link")
        with self.assertRaises(Denied):
            self.gw.call("t1", "fs.write", {"path": "link/evil.py", "content": "x"}, frozenset({"fs.write"}))
        self.assertFalse((self.root / "evil.py").exists())

    def test_tier3_denied_without_approval(self):
        with self.assertRaises(Denied):
            self.gw.call("t1", "shell.run", {"cmd": "rm -rf /"}, frozenset({"shell.run"}))
        self.assertEqual(self.spied, [])

    def test_tier3_denied_when_approver_says_no_or_is_silent(self):
        for approver in (lambda *a: False, lambda *a: None):
            gw = ToolGateway(self.root / "sb2", approver=approver, handlers=self.handlers)
            with self.assertRaises(Denied):
                gw.call("t1", "shell.run", {}, frozenset({"shell.run"}))
        self.assertEqual(self.spied, [])

    def test_tier3_with_approval_still_needs_a_registered_handler(self):
        gw = ToolGateway(self.root / "sb3", approver=lambda *a: True)
        with self.assertRaises(Denied):
            gw.call("t1", "pkg.install", {}, frozenset({"pkg.install"}))

    def test_network_denied_even_when_allowed(self):
        with self.assertRaises(Denied):
            self.gw.call("t1", "net.fetch", {"url": "https://example.com"}, frozenset({"net.fetch"}))

    def test_audit_logs_decisions_but_not_content(self):
        self.gw.call("t1", "fs.write", {"path": "ok.py", "content": "SECRET123"}, frozenset({"fs.write"}))
        with self.assertRaises(Denied):
            self.gw.call("t1", "fs.write", {"path": "../no.py", "content": "SECRET123"}, frozenset({"fs.write"}))
        log = (self.root / "audit.jsonl").read_text()
        self.assertEqual(log.count("\n"), 4)  # each call: the attempt, then how it ended
        self.assertLess(log.index('"attempt"'), log.index('"allow"'))
        self.assertIn('"allow"', log)
        self.assertIn("deny: path escapes", log)
        self.assertNotIn("SECRET123", log)


if __name__ == "__main__":
    unittest.main()
