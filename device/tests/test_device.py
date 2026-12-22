"""Tests for the device agent. Run: cd device && python3 -m unittest discover -s tests"""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # device package
sys.path.insert(0, str(HERE.parent.parent / "bridge"))  # bridge package

from mahiki_device.agent import BridgeClient, DeviceAgent  # noqa: E402
from mahiki_device.approvals import ApprovalStore, command_hash  # noqa: E402
from mahiki_device.files import FileOps, OpError  # noqa: E402
from mahiki_device.gates import check_path, decide, decide_command  # noqa: E402
from mahiki_bridge import Bridge, build_server  # noqa: E402

TOKEN = "t" * 24


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "root")
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.root)
        os.makedirs(self.state)
        self.outside = os.path.join(self.tmp, "outside.txt")
        Path(self.outside).write_text("x")

    def test_inside_root_allowed(self):
        p = os.path.join(self.root, "a.txt")
        self.assertEqual(check_path(p, [self.root], self.state), os.path.realpath(p))

    def test_outside_root_refused(self):
        with self.assertRaises(PermissionError):
            check_path(self.outside, [self.root], self.state)

    def test_symlink_escape_refused(self):
        link = os.path.join(self.root, "link")
        os.symlink(self.outside, link)
        with self.assertRaises(PermissionError):
            check_path(link, [self.root], self.state)

    def test_state_folder_refused(self):
        with self.assertRaises(PermissionError):
            check_path(os.path.join(self.state, "approval.key"), [self.tmp], self.state)

    def test_secret_names_refused(self):
        for name in (".env", ".env.prod", "id_rsa", "server.pem", "credentials.json"):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                check_path(os.path.join(self.root, name), [self.root], self.state)

    def test_secret_folder_refused(self):
        d = os.path.join(self.root, ".ssh")
        os.makedirs(d)
        with self.assertRaises(PermissionError):
            check_path(os.path.join(d, "config"), [self.root], self.state)

    def test_commands(self):
        self.assertTrue(decide_command(["git", "status"]).allowed)
        for argv in (["sudo", "ls"], ["/usr/bin/ssh", "host"], ["SU"], [], "ls -la", ["ls", "\x00"]):
            with self.subTest(argv=argv):
                self.assertFalse(decide_command(argv).allowed)

    def test_unknown_op_refused(self):
        self.assertFalse(decide("delete_everything").allowed)
        self.assertEqual(decide("run_command").tier, 2)


class FileOpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "root")
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.root)
        self.ops = FileOps([self.root], self.state)
        self.f = os.path.join(self.root, "notes.txt")

    def test_write_then_read_and_backup(self):
        self.ops.write_file(self.f, "one")
        out = self.ops.write_file(self.f, "two")
        self.assertIsNotNone(out["backup"])
        self.assertEqual(Path(out["backup"]).read_text(), "one")
        self.assertEqual(self.ops.read_file(self.f)["text"], "two")

    def test_edit_must_match_once(self):
        self.ops.write_file(self.f, "a b a")
        with self.assertRaises(OpError):
            self.ops.edit_file(self.f, "a", "z")
        self.ops.edit_file(self.f, "b", "z")
        self.assertEqual(self.ops.read_file(self.f)["text"], "a z a")

    def test_binary_and_size_limits(self):
        Path(self.f).write_bytes(b"\xff\xfe\x00bin")
        with self.assertRaises(OpError):
            self.ops.read_file(self.f)
        with self.assertRaises(OpError):
            self.ops.write_file(os.path.join(self.root, "big"), "x" * (1024 * 1024 + 1))

    def test_list_dir(self):
        self.ops.write_file(self.f, "hi")
        names = [e["name"] for e in self.ops.list_dir(self.root)["entries"]]
        self.assertIn("notes.txt", names)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.store = ApprovalStore(self.state)
        self.store.ensure()
        self.cwd = tempfile.mkdtemp()

    def test_approve_once(self):
        rec = self.store.request(["git", "status"], self.cwd, "ag_builder", None)
        self.store.approve(rec["id"])
        self.assertIsNotNone(self.store.take_approved(rec["id"], "ag_builder"))
        self.assertIsNone(self.store.take_approved(rec["id"], "ag_builder"))  # single use

    def test_wrong_requester_refused(self):
        rec = self.store.request(["ls"], self.cwd, "ag_builder", None)
        self.store.approve(rec["id"])
        self.assertIsNone(self.store.take_approved(rec["id"], "ag_other"))

    def test_tampered_command_refused(self):
        rec = self.store.request(["ls"], self.cwd, "ag_builder", None)
        self.store.approve(rec["id"])
        path = self.store.done_dir / f"{rec['id']}.json"
        data = json.loads(path.read_text())
        data["argv"] = ["rm", "-rf", "/"]
        data["digest"] = command_hash(data["argv"], data["cwd"])
        path.write_text(json.dumps(data))
        self.assertIsNone(self.store.take_approved(rec["id"], "ag_builder"))

    def test_deny_and_bad_ids(self):
        rec = self.store.request(["ls"], self.cwd, "ag_builder", None)
        self.store.deny(rec["id"])
        with self.assertRaises(KeyError):
            self.store.approve(rec["id"])
        with self.assertRaises(ValueError):
            self.store.approve("../../etc")


class DeviceIntegrationTests(unittest.TestCase):
    """Real bridge on a local port, one device agent, and a fake builder agent."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.root = os.path.join(cls.tmp, "root")
        cls.state = os.path.join(cls.tmp, "state")
        os.makedirs(cls.root)
        os.makedirs(cls.state)
        bridge = Bridge(os.path.join(cls.tmp, "bridge.db"))
        cls.server = build_server(bridge, TOKEN, "127.0.0.1", 0)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.client = BridgeClient(cls.url, TOKEN)
        cls.client.call("POST", "/v1/agents", {"id": "ag_builder", "name": "Builder", "role": "builder"})
        cls.store = ApprovalStore(cls.state)
        cls.agent = DeviceAgent(cls.client, "dev_test", "Test laptop",
                                FileOps([cls.root], cls.state), cls.store, cls.state)
        cls.agent.register()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def ask(self, body):
        self.client.call("POST", "/v1/messages", {
            "from_agent": "ag_builder", "to_agent": "dev_test", "kind": "request", "body": body})
        self.agent.poll_once()
        inbox = self.client.call("GET", "/v1/agents/ag_builder/inbox?limit=50")
        results = [m for m in inbox["messages"] if m["kind"] == "result"]
        self.client.call("POST", "/v1/agents/ag_builder/ack", {"seq": inbox["messages"][-1]["seq"]})
        return results[-1]["body"]

    def test_write_edit_read_round_trip(self):
        f = os.path.join(self.root, "plan.md")
        self.assertTrue(self.ask({"op": "write_file", "path": f, "content": "v1 plan"})["ok"])
        self.assertTrue(self.ask({"op": "edit_file", "path": f, "old": "v1", "new": "v2"})["ok"])
        got = self.ask({"op": "read_file", "path": f})
        self.assertEqual(got["data"]["text"], "v2 plan")

    def test_refused_paths_come_back_as_errors(self):
        r = self.ask({"op": "read_file", "path": "/etc/passwd"})
        self.assertFalse(r["ok"])

    def test_command_needs_approval_then_runs_once(self):
        r = self.ask({"op": "run_command", "argv": ["python3", "-c", "print('hi')"], "cwd": self.root})
        self.assertEqual(r["data"]["status"], "pending_approval")
        aid = r["data"]["approval_id"]
        # not approved yet: nothing runs
        bad = self.ask({"op": "run_command", "argv": ["python3", "-c", "print('hi')"],
                        "cwd": self.root, "approval_id": aid})
        self.assertFalse(bad["ok"])
        self.store.approve(aid)
        done = self.ask({"op": "run_command", "argv": ["python3", "-c", "print('hi')"],
                         "cwd": self.root, "approval_id": aid})
        self.assertEqual(done["data"]["stdout"].strip(), "hi")
        again = self.ask({"op": "run_command", "argv": ["python3", "-c", "print('hi')"],
                          "cwd": self.root, "approval_id": aid})
        self.assertFalse(again["ok"])

    def test_denied_tool_never_gets_an_approval(self):
        before = len(self.store.list_pending())
        r = self.ask({"op": "run_command", "argv": ["sudo", "cat", "/etc/shadow"], "cwd": self.root})
        self.assertFalse(r["ok"])
        self.assertEqual(len(self.store.list_pending()), before)


if __name__ == "__main__":
    unittest.main()
