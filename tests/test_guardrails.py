"""Pre-action hooks: hard guardrails on every tool path, including externally registered tools."""
import tempfile
import unittest
from pathlib import Path

from mahiki.gateway import Denied, ToolGateway


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.seen = []

    def tearDown(self):
        self.tmp.cleanup()

    def gateway(self, hooks=(), approver=None):
        return ToolGateway(self.root / "sb", approver=approver, hooks=list(hooks))

    def test_hook_that_says_no_blocks_a_safe_looking_write(self):
        gw = self.gateway(hooks=[lambda t, tool, a: "no writes today" if tool == "fs.write" else None])
        with self.assertRaises(Denied) as ctx:
            gw.call("t", "fs.write", {"path": "a.py", "content": "x"}, frozenset({"fs.write"}))
        self.assertIn("hook: no writes today", str(ctx.exception))
        self.assertFalse((gw.sandbox / "a.py").exists())

    def test_hook_runs_on_reads_too(self):
        gw = self.gateway(hooks=[lambda t, tool, a: self.seen.append(tool) or None])
        (gw.sandbox / "r.txt").write_text("hi")
        gw.call("t", "fs.read", {"path": "r.txt"}, frozenset({"fs.read"}))
        self.assertEqual(self.seen, ["fs.read"])

    def test_broken_hook_fails_closed(self):
        def broken(t, tool, a):
            raise RuntimeError("bug in hook")

        gw = self.gateway(hooks=[broken])
        with self.assertRaises(Denied):
            gw.call("t", "fs.write", {"path": "a.py", "content": "x"}, frozenset({"fs.write"}))
        self.assertFalse((gw.sandbox / "a.py").exists())

    def test_hook_denies_before_approval_is_asked(self):
        asked = []
        gw = self.gateway(
            hooks=[lambda t, tool, a: "blocked by policy"],
            approver=lambda *a: asked.append(a) or True,
        )
        gw._handlers["shell.run"] = lambda args: "ran"
        with self.assertRaises(Denied):
            gw.call("t", "shell.run", {}, frozenset({"shell.run"}))
        self.assertEqual(asked, [], "approval must not be requested once a hook says no")

    def test_external_tool_registered_through_gateway_is_checked(self):
        ran = []
        gw = self.gateway(hooks=[lambda t, tool, a: "no mail" if tool == "mail.send" else None])
        gw.register_tool("mail.send", 3, lambda args: ran.append(args) or "sent")
        gw.register_tool("docs.search", 0, lambda args: "found")

        with self.assertRaises(Denied):  # tier 3, no approver: denied
            gw.call("t", "mail.send", {"to": "x"}, frozenset({"mail.send"}))
        with self.assertRaises(Denied):  # tier 3 with approval, but a hook blocks it
            gw2 = ToolGateway(self.root / "sb3", approver=lambda *a: True, hooks=[lambda t, tool, a: "no mail"])
            gw2.register_tool("mail.send", 3, lambda args: ran.append(args))
            gw2.call("t", "mail.send", {}, frozenset({"mail.send"}))
        self.assertEqual(ran, [])
        self.assertEqual(gw.call("t", "docs.search", {"q": "x"}, frozenset({"docs.search"})), "found")

    def test_registered_tool_still_needs_allow_list(self):
        gw = self.gateway()
        gw.register_tool("docs.search", 0, lambda args: "found")
        with self.assertRaises(Denied):
            gw.call("t", "docs.search", {}, frozenset())

    def test_bad_tier_rejected_at_registration(self):
        with self.assertRaises(ValueError):
            self.gateway().register_tool("x", 9, lambda a: None)

    def test_hook_reason_is_audited(self):
        gw = ToolGateway(self.root / "sb", audit_path=self.root / "audit.jsonl",
                         hooks=[lambda t, tool, a: "policy"])
        with self.assertRaises(Denied):
            gw.call("t", "fs.write", {"path": "a", "content": "SECRET"}, frozenset({"fs.write"}))
        log = (self.root / "audit.jsonl").read_text()
        self.assertIn("deny: hook: policy", log)
        self.assertNotIn("SECRET", log)


if __name__ == "__main__":
    unittest.main()
