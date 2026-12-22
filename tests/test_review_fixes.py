"""One test for each finding in the independent review of PR #12.

1 reset from another process ends live sessions
2 one slow chat does not hold up other users
3 HTTP user creation is off by default, the same answer for every name, admin key needed
4 tiers cannot be lowered, and the guardrail hooks run in the server path
5 bounded login state, bounded sessions, bounded open files, approvals not spent by failures, wider redaction
"""
import http.client
import json
import tempfile
import threading
import unittest
from tests.conv_helper import chat_in_conversation
from mahiki.approvals import approval_scope
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.gateway import Denied, ToolGateway
from mahiki.history import redact
from mahiki.resilience import RoutedModel
from mahiki.service import ApiError, Service
from mahiki.users import Users
from tests.support import good_responder
from tests.support import device_headers
from tests.support import decide


class Fix1CrossProcessReset(unittest.TestCase):
    def test_reset_in_another_process_ends_a_live_session_here(self):
        with tempfile.TemporaryDirectory() as root:
            server_side = Service(root, ScriptedModel(good_responder))   # the running server
            made = server_side.create_user("Asha")
            token = server_side.login("Asha", made["key"])["token"]
            self.assertIsNotNone(server_side.user_for_token(token))

            admin_cli = Service(root, ScriptedModel(good_responder))     # a separate `reset-key` run
            admin_cli.reset_key("Asha")
            admin_cli.close()

            self.assertIsNone(server_side.user_for_token(token))         # the live session is refused
            server_side.close()

    def test_reset_is_stored_in_the_database_not_only_in_memory(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            made = svc.create_user("Asha")
            svc.reset_key("Asha")
            svc.close()
            reopened = Users(Path(root) / "users.db")
            gen = reopened.db.execute("SELECT session_gen FROM users").fetchone()[0]
            reopened.close()
            self.assertEqual(gen, 1)
            self.assertTrue(made["key"])


class Fix1RealSubprocess(unittest.TestCase):
    def test_the_real_reset_key_command_ends_the_running_servers_session(self):
        import os
        import subprocess
        import sys
        from tests.backup_key import KEY, key_env

        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as keys:
            server_side = Service(root, ScriptedModel(good_responder), journal_key=KEY)
            key = server_side.create_user("Asha")["key"]
            token = server_side.login("Asha", key)["token"]
            env = dict(os.environ, MAHIKI_HOME=root, **key_env(keys))
            done = subprocess.run(
                [sys.executable, "-m", "mahiki", "reset-key", "Asha"],
                cwd=repo, env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIsNone(server_side.user_for_token(token))  # the live session is refused
            server_side.close()


class Fix2PerUserLocks(unittest.TestCase):
    def test_a_slow_model_call_for_one_user_does_not_hold_up_another(self):
        entered, release = threading.Event(), threading.Event()

        def responder(system, user):
            if "SLOW" in user:
                entered.set()
                release.wait(10)
            return good_responder(system, user)

        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(responder))
            a = svc.users.get(svc.create_user("Asha")["user"]["id"])
            b = svc.users.get(svc.create_user("Ben")["user"]["id"])
            slow = threading.Thread(target=lambda: chat_in_conversation(svc, a, "python: SLOW task"))
            slow.start()
            self.assertTrue(entered.wait(5), "the slow call never reached the model")
            done = threading.Event()
            threading.Thread(target=lambda: (chat_in_conversation(svc, b, "explain what a verb is"), done.set()), daemon=True).start()
            fast_finished = done.wait(5)
            release.set()
            slow.join(10)
            svc.close()
            self.assertTrue(fast_finished, "another user waited for the slow model call")

    def test_the_shared_model_router_is_not_locked_during_a_model_call(self):
        in_call, finish = threading.Event(), threading.Event()

        class SlowAdapter:
            name = "slow"

            def complete(self, system, user, max_tokens):
                in_call.set()
                finish.wait(10)
                return "{}"

        routed = RoutedModel([("slow", SlowAdapter())])
        worker = threading.Thread(target=lambda: routed.complete("s", "u", 10), daemon=True)
        worker.start()
        self.assertTrue(in_call.wait(5))
        result = {}
        probe = threading.Thread(target=lambda: result.update(states=routed.route_states()), daemon=True)
        probe.start()
        probe.join(3)
        finish.set()
        worker.join(5)
        self.assertEqual(result.get("states"), {"slow": "closed"})


class Fix3UserCreation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.svc.create_user("Asha")
        cls.server = make_server(cls.svc, port=0, admin_key="adm_test_key_1234567890abcdef")
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def post(self, name, admin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"X-Requested-With": "mahiki", "Content-Type": "application/json"}
        headers.update(device_headers(self.svc))
        if admin is not None:
            headers["X-Admin-Key"] = admin
        conn.request("POST", "/api/v1/users", body=json.dumps({"name": name}).encode(), headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_without_the_admin_key_every_name_gets_the_same_answer(self):
        self.assertEqual(self.post("Asha"), self.post("Zed"))
        self.assertEqual(self.post("Asha")[0], 403)
        self.assertEqual(self.post("Zed", admin="wrong")[0], 403)

    def test_with_the_admin_key_a_new_user_is_created(self):
        status, data = self.post("Mira", admin="adm_test_key_1234567890abcdef")
        self.assertEqual(status, 201)
        self.assertTrue(json.loads(data)["key"].startswith("k_"))

    def test_server_without_an_admin_key_never_creates_over_http(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            server = make_server(svc, port=0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
                conn.request("POST", "/api/v1/users", body=b'{"name":"Nope"}',
                             headers={"X-Requested-With": "mahiki", "X-Admin-Key": "anything", **device_headers(svc)})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
                rows = svc.users.db.execute("SELECT COUNT(*) FROM users WHERE name = 'Nope'").fetchone()[0]
                self.assertEqual(rows, 0)
            finally:
                server.shutdown()
                server.server_close()
                svc.close()


class Fix4TiersAndHooks(unittest.TestCase):
    def test_a_built_in_tier_cannot_be_lowered_by_registering_the_same_name(self):
        gw = ToolGateway(Path(tempfile.mkdtemp()) / "sb")
        with self.assertRaises(ValueError):
            gw.register_tool("fs.delete", 0, lambda args: "gone")

    def test_a_registered_tool_cannot_be_registered_again_at_a_lower_tier(self):
        gw = ToolGateway(Path(tempfile.mkdtemp()) / "sb")
        gw.register_tool("mail.send", 3, lambda args: "sent")
        with self.assertRaises(ValueError):
            gw.register_tool("mail.send", 0, lambda args: "sent")

    def test_the_tier_table_is_read_only(self):
        gw = ToolGateway(Path(tempfile.mkdtemp()) / "sb")
        with self.assertRaises(TypeError):
            gw.tiers["fs.delete"] = 0

    def test_fs_delete_still_needs_approval_after_an_attempt_to_lower_it(self):
        gw = ToolGateway(Path(tempfile.mkdtemp()) / "sb", approver=lambda *a: False)
        (gw.sandbox / "x.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(Denied):
            gw.call("t", "fs.delete", {"path": "x.txt"}, frozenset({"fs.delete"}))
        self.assertTrue((gw.sandbox / "x.txt").exists())

    def test_the_server_path_runs_the_guardrail_hooks(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            user = svc.users.get(svc.create_user("Asha")["user"]["id"])
            with svc.workspaces.locked(user.id) as ws:
                self.assertGreaterEqual(len(ws.gateway.hooks), 2)
                (ws.gateway.sandbox / ".env").write_text("SECRET=1", encoding="utf-8")
            reply = chat_in_conversation(svc, user, "delete .env")
            self.assertEqual(reply["state"], "rejected")
            self.assertEqual(svc.approvals(user), [])  # the hook said no before anyone was asked
            svc.close()


class Fix5Limits(unittest.TestCase):
    def test_failed_login_state_is_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            users = Users(Path(root) / "u.db")
            with mock.patch("mahiki.users.MAX_TRACKED", 5):
                for i in range(30):
                    with self.assertRaises(Exception):
                        users.login(f"name{i:02d}", "k_wrong")
            self.assertLessEqual(len(users._fails), 5)
            users.close()

    def test_live_sessions_are_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            svc.create_user("Asha")
            key = svc.reset_key("Asha")["key"]
            with mock.patch("mahiki.users.MAX_TRACKED", 3):
                for _ in range(10):
                    svc.login("Asha", key)
                self.assertLessEqual(len(svc.users._tokens), 3)
            svc.close()

    def test_open_workspaces_are_bounded_and_an_evicted_user_keeps_their_approval(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch("mahiki.workspace.MAX_OPEN", 2):
                svc = Service(root, ScriptedModel(good_responder))
                users = [svc.users.get(svc.create_user(n)["user"]["id"]) for n in ("Asha", "Ben", "Cara", "Dev", "Eli")]
                asha = users[0]
                with svc.workspaces.locked(asha.id) as ws:
                    (ws.gateway.sandbox / "note.txt").write_text("x", encoding="utf-8")
                chat_in_conversation(svc, asha, "delete note.txt")  # a pending approval for Asha
                for other in users[1:]:
                    chat_in_conversation(svc, other, "explain what a verb is")
                self.assertLessEqual(svc.workspaces.open_count(), 2)
                self.assertEqual(len(svc.approvals(asha)), 1)  # the approval survived the workspace closing
                decide(svc, asha, svc.approvals(asha)[0]["id"], True)
                self.assertEqual(chat_in_conversation(svc, asha, "delete note.txt")["state"], "done")
                svc.close()

    def test_a_failed_delete_does_not_spend_the_approval(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            user = svc.users.get(svc.create_user("Asha")["user"]["id"])
            with svc.workspaces.locked(user.id) as ws:
                (ws.gateway.sandbox / "docs").mkdir()  # a folder: delete will fail with "not a file"
            chat_in_conversation(svc, user, "delete docs")
            decide(svc, user, svc.approvals(user)[0]["id"], True)
            self.assertEqual(chat_in_conversation(svc, user, "delete docs")["state"], "rejected")
            queue = svc.workspaces.approvals_for(user.id)
            cid = svc._test_conversations[user.id]  # approvals match only inside their conversation (#47)
            with approval_scope(f"conv:{cid}"):
                self.assertTrue(queue.approver("t", "fs.delete", {"path": "docs"}))  # still approved, not used up
            svc.close()

    def test_a_successful_delete_does_spend_the_approval(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            user = svc.users.get(svc.create_user("Asha")["user"]["id"])
            with svc.workspaces.locked(user.id) as ws:
                (ws.gateway.sandbox / "old.txt").write_text("x", encoding="utf-8")
            chat_in_conversation(svc, user, "delete old.txt")
            decide(svc, user, svc.approvals(user)[0]["id"], True)
            self.assertEqual(chat_in_conversation(svc, user, "delete old.txt")["state"], "done")
            queue = svc.workspaces.approvals_for(user.id)
            self.assertFalse(queue.approver("t", "fs.delete", {"path": "old.txt"}))  # spent: asks again
            svc.close()

    def test_wider_redaction_covers_gate_codes_and_pins(self):
        self.assertNotIn("9911", redact("my gate code is 9911"))
        self.assertNotIn("hunter2", redact("wifi password: hunter2"))
        self.assertNotIn("1234", redact("my pin is 1234"))
        self.assertIn("[redacted]", redact("my gate code is 9911"))
        self.assertEqual(redact("the bus leaves at 9"), "the bus leaves at 9")


if __name__ == "__main__":
    unittest.main()
