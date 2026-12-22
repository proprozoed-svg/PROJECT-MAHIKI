"""I. policy.json parsing and fail-open (29-31), and safe mode switched on during a pending approval (N05)."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from mahiki import policy as policy_mod
from mahiki.gateway import Denied, NeedsApproval, ToolGateway
from mahiki.policy import PolicyEngine, load

from .fakes import FakeJournal


class I(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.path = self.folder / "policy.json"

    def tearDown(self):
        self._tmp.cleanup()

    def assert_invalid_and_fast(self, label):
        result = {}
        t = threading.Thread(target=lambda: result.update(r=load(self.folder)), daemon=True)
        t.start()
        t.join(3)
        self.assertFalse(t.is_alive(), f"{label}: load() hung")
        policy, error = result["r"]
        self.assertIsNone(policy, f"{label}: read as a valid policy")
        self.assertIsNotNone(error, label)
        engine = PolicyEngine(self.folder, FakeJournal(), "u")
        self.assertEqual(engine.decide("fs.write", 1)[0], "deny", label)
        self.assertTrue(engine.quiet_now(), label)

    def reset(self):
        if self.path.is_dir() and not self.path.is_symlink():
            self.path.rmdir()
        elif os.path.lexists(self.path):
            os.unlink(self.path)  # a file, a link or a named pipe

    def test_a29_special_files(self):
        cases = {
            "fifo": lambda: os.mkfifo(self.path),
            "directory": lambda: self.path.mkdir(),
            "broken link": lambda: os.symlink(self.folder / "nope", self.path),
            "link to /dev/zero": lambda: os.symlink("/dev/zero", self.path),
            "16385 bytes": lambda: self.path.write_text('{"version": 1}' + " " * (16385 - 14)),
            "invalid utf-8": lambda: self.path.write_bytes(b'{"version": 1, "deny_tools": ["\xff"]}'),
            "10000 nested [": lambda: self.path.write_text("[" * 10000),
            "5000 nested {": lambda: self.path.write_text('{"a":' * 3000),
            "link to a fifo": lambda: (os.mkfifo(self.folder / "p"), os.symlink(self.folder / "p", self.path)),
            "empty file": lambda: self.path.write_text(""),
            "null": lambda: self.path.write_text("null"),
        }
        for label, make in cases.items():
            with self.subTest(label):
                self.reset()
                if (self.folder / "p").exists():
                    os.unlink(self.folder / "p")
                make()
                self.assert_invalid_and_fast(label)

    def test_a30_weaker_meanings_rejected(self):
        bad = ['{"version": 1, "version": 1}', '{"version": true}', '{"version": 1, "ask_tiers": [true]}',
               '{"version": 1, "deny_tools": ["NET.FETCH"]}', '{"version": 1, "ask_tiers": [2.0]}',
               '{"version": 1, "deny_tools": "net.fetch"}', '{"version": 1, "ask_tiers": [NaN]}',
               '{"version": 1, "deny_tools": ["net.fetch "]}', '{"version": 1, "Deny_tools": ["net.fetch"]}',
               '{"version": 1, "quiet_hours": {"start": "23:00", "end": "7:00", "timezone": "UTC"}}',
               '{"version": 1, "quiet_hours": {"start": "\u0662\u0663:00", "end": "07:00", "timezone": "UTC"}}']
        accepted = []
        for text in bad:
            try:
                policy_mod.parse(text)
                accepted.append(text)
            except policy_mod.PolicyError:
                pass
        self.assertEqual(accepted, [])

    def test_a30_model_cloud_can_be_denied(self):
        p = policy_mod.parse('{"version": 1, "deny_tools": ["model.cloud"]}')
        self.assertIn("model.cloud", p.deny_tools)

    def gateway(self, approver):
        sandbox = self.folder / "sandbox"
        sandbox.mkdir(exist_ok=True)
        engine = PolicyEngine(self.folder, FakeJournal(), "u", server_safe=lambda: self.safe)
        gw = ToolGateway(sandbox, audit_path=self.folder / "audit.jsonl", approver=approver)
        gw.policy = engine
        return gw

    def test_a31_policy_changes_to_deny_while_approval_pending(self):
        self.safe = False
        self.path.write_text(json.dumps({"version": 1, "ask_tools": ["fs.write"]}))

        def approver(task, tool, args):
            self.path.write_text(json.dumps({"version": 1, "deny_tools": ["fs.write"]}))
            return True
        gw = self.gateway(approver)
        with self.assertRaises(Denied):
            gw.call("t", "fs.write", {"path": "x.txt", "content": "hi"}, {"fs.write"})
        self.assertFalse((self.folder / "sandbox" / "x.txt").exists())

    def test_n05_safe_mode_on_while_approval_pending(self):
        self.safe = False
        self.path.write_text(json.dumps({"version": 1, "ask_tools": ["fs.write"]}))

        def approver(task, tool, args):
            self.safe = True
            return True
        gw = self.gateway(approver)
        with self.assertRaises(Denied):
            gw.call("t", "fs.write", {"path": "y.txt", "content": "hi"}, {"fs.write"})
        self.assertFalse((self.folder / "sandbox" / "y.txt").exists())

    def test_n06_policy_made_invalid_while_approval_pending(self):
        self.safe = False
        self.path.write_text(json.dumps({"version": 1, "ask_tools": ["fs.write"]}))

        def approver(task, tool, args):
            self.path.write_text("{broken")
            return True
        gw = self.gateway(approver)
        with self.assertRaises(Denied):
            gw.call("t", "fs.write", {"path": "z.txt", "content": "hi"}, {"fs.write"})


RACE = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from mahiki import policy
folder = Path(sys.argv[2])
real = Path.is_file
def is_file_then_swap(self):
    ok = real(self)
    if self.name == "policy.json" and ok:
        os.unlink(self); os.mkfifo(self)  # the swap lands between the check and the open
    return ok
Path.is_file = is_file_then_swap
print(policy.load(folder))
'''


class N07CheckThenOpenRace(unittest.TestCase):
    def test_n07_file_swapped_for_fifo_after_check(self):
        """load() checks is_file() then opens by name. A named pipe swapped in between blocks the open forever
        (the gateway thread, and the user's lock, hang). Open with O_NONBLOCK and fstat the open handle instead."""
        import subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "policy.json").write_text('{"version": 1}')
            try:
                out = subprocess.run([sys.executable, "-c", RACE, str(Path(__file__).resolve().parents[2]), tmp],
                                     capture_output=True, text=True, timeout=4)
                hung = False
            except subprocess.TimeoutExpired:
                hung = True
        self.assertFalse(hung, "load() blocked on a named pipe swapped in after the is_file() check")


class N16AutoApproveRespectsPolicy(unittest.TestCase):
    """New on the target head: ToolGateway.auto_approve lets a small payment.intent skip the phone tap.
    Safe mode, deny_tools, an invalid policy.json and ask_tools must still win over it."""

    def run_case(self, policy_text, safe):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            if policy_text is not None:
                (folder / "policy.json").write_text(policy_text)
            engine = PolicyEngine(folder, FakeJournal(), "u", server_safe=lambda: safe)
            asked = []
            gw = ToolGateway(folder / "sandbox", audit_path=folder / "audit.jsonl", policy=engine,
                             approver=lambda t, tool, a: asked.append(tool) and False,
                             auto_approve=lambda tool, a: True, handlers={"payment.intent": lambda a: "paid"})
            try:
                return gw.call("t", "payment.intent", {"amount": 1}, {"payment.intent"}), asked
            except (Denied, NeedsApproval) as exc:
                return type(exc).__name__, asked

    def test_n16_auto_approve_cannot_beat_policy_or_safe_mode(self):
        cases = {
            "safe mode": (None, True),
            "deny_tools": ('{"version": 1, "deny_tools": ["payment.intent"]}', False),
            "invalid policy": ("{broken", False),
            "ask_tools": ('{"version": 1, "ask_tools": ["payment.intent"]}', False),
            "ask_tiers 3": ('{"version": 1, "ask_tiers": [3]}', False),
        }
        paid = [name for name, (text, safe) in cases.items() if self.run_case(text, safe)[0] == "paid"]
        self.assertEqual(paid, [], "auto-approved payment ran despite the rule")
