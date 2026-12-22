"""Backend interface tests. No Qt needed. HttpApi is tested against a small local stub server."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mahiki_desktop.api import LOCKED, SESSION_ENDED, ApiError, HttpApi, MockApi, action_hash, parse_plan_line


class ParsePlanTests(unittest.TestCase):
    def test_status_prefix_is_read(self):
        step = parse_plan_line("[done] Run checks")
        self.assertEqual((step.text, step.status), ("Run checks", "done"))

    def test_no_prefix_means_pending(self):
        self.assertEqual(parse_plan_line("Reply").status, "pending")


class MockApiTests(unittest.TestCase):
    def test_remember_then_forget(self):
        api = MockApi()
        api.chat("remember I like tea")
        facts = api.facts()
        self.assertIn("I like tea", [f.text for f in facts])
        self.assertTrue(api.forget(facts[-1].id))
        self.assertNotIn("I like tea", [f.text for f in api.facts()])

    def test_write_request_needs_approval_then_approve_clears_it(self):
        api = MockApi()
        reply = api.chat("please write the todo file")
        pending = api.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].tier, 3)
        self.assertIn("notes/todo.md", pending[0].action)
        self.assertFalse(api.decide(pending[0].id, True), "an approval without the user's key is refused")
        self.assertEqual(len(api.pending()), 1)
        self.assertTrue(api.decide(pending[0].id, True, "k_test_user_key", action_hash(pending[0].action)))
        self.assertEqual(api.pending(), [])
        self.assertEqual(len(api.plan(reply.task_id)), 5)

    def test_mock_conversations_record_and_title_from_the_first_message(self):
        api = MockApi()
        cid = api.new_conversation()
        api.chat("explain Newton's second law", cid)
        self.assertEqual(api.list_conversations()[0].title, "explain Newton's second law")
        lines = api.open_conversation(cid)
        self.assertEqual([line.role for line in lines], ["You", "Study"])
        self.assertTrue(api.delete_conversation(cid))
        self.assertEqual(api.list_conversations(), [])
        with self.assertRaises(ApiError):
            api.open_conversation(cid)

    def test_empty_message_is_rejected(self):
        self.assertEqual(MockApi().chat("   ").state, "rejected")


class _Stub(BaseHTTPRequestHandler):
    """Speaks API v1 as documented in docs/API.md, so the client is tested against the real shapes."""
    seen = []
    convs = {"c1": "Maths help"}
    logged_out = False
    rules = "Answer in short bullets."

    def log_message(self, *a):
        return

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self):
        return self.headers.get("Authorization") == "Bearer t_good"

    def do_GET(self):
        _Stub.seen.append(("GET", self.path, self.headers.get("X-Requested-With"), self.headers.get("Authorization")))
        if not self._auth_ok():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/settings":
            return self._json({"rules": _Stub.rules})
        if self.path == "/api/v1/status":
            return self._json({"server": {"up": True, "api": "v1"},
                               "ollama": {"url": "http://localhost:11434", "reachable": True},
                               "models": [{"name": "qwen3.5:9b", "roles": ["study"], "installed": True, "pull": None},
                                          {"name": "phi4-mini", "roles": ["study"], "installed": False,
                                           "pull": "ollama pull phi4-mini"}],
                               "routes": []})
        if self.path == "/api/v1/conversations":
            return self._json({"conversations": [{"id": c, "title": t, "updated": 1.0, "turns": 0}
                                                 for c, t in _Stub.convs.items()]})
        if self.path.startswith("/api/v1/conversations/"):
            cid = self.path.rsplit("/", 1)[1]
            if cid not in _Stub.convs:
                return self._json({"error": "not found"}, 404)
            return self._json({"id": cid, "title": _Stub.convs[cid], "created": 1.0, "updated": 1.0,
                               "turns": [{"role": "user", "text": "hi", "created": 1.0},
                                         {"role": "assistant", "text": "hello", "created": 1.0}]})
        if self.path == "/api/v1/memory":
            return self._json({"facts": [{"id": 4, "text": "Likes maths", "source": "user"}]})
        if self.path == "/api/v1/approvals":
            return self._json({"pending": [{"id": 9, "task_id": "t", "tool": "shell.run", "tier": 3, "action": "shell.run {}"}]})
        if self.path == "/api/v1/tasks/t/plan":
            return self._json({"plan": [{"idx": 0, "title": "Read the goal", "state": "done"},
                                        {"idx": 1, "title": "Draft", "state": "running"}]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Stub.seen.append(("POST", self.path, self.headers.get("X-Requested-With"), body))
        if self.path == "/api/v1/login":
            if body.get("name") == "Locked":
                return self._json({"error": "locked"}, 429)
            if body == {"name": "Asha", "key": "good-key"}:
                return self._json({"token": "t_good", "expires_in": 43200, "user": {"id": "1", "name": "Asha"}})
            return self._json({"error": "wrong name or key"}, 401)
        if not self._auth_ok():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/logout":
            _Stub.logged_out = True
            return self._json({"ok": True})
        if self.path == "/api/v1/chat":
            return self._json({"task_id": "t1", "specialist": "study", "state": "done", "text": "hi",
                               "checks": ["ok"], "plan": ["[done] Read"],
                               "conversation": body.get("conversation") or "c1"})
        if self.path == "/api/v1/conversations":
            if len(_Stub.convs) >= 100:
                return self._json({"error": "conversation limit reached"}, 409)
            cid = f"c{len(_Stub.convs) + 2}"
            _Stub.convs[cid] = ""
            return self._json({"id": cid, "title": "", "turns": 0}, 201)
        if self.path == "/api/v1/approvals/9":
            return self._json({"ok": True})
        if self.path == "/api/v1/approvals/77":
            return self._json({"error": "not found"}, 404)
        self._json({"error": "not found"}, 404)

    def do_PUT(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Stub.seen.append(("PUT", self.path, self.headers.get("X-Requested-With"), body))
        if not self._auth_ok():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/settings":
            if len(body.get("rules", "").splitlines()) > 200:
                return self._json({"error": "too many lines"}, 400)
            _Stub.rules = body["rules"]
            return self._json({"rules": _Stub.rules})
        self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        _Stub.seen.append(("DELETE", self.path, self.headers.get("X-Requested-With"), self.headers.get("Authorization")))
        if not self._auth_ok():
            return self._json({"error": "unauthorized"}, 401)
        if self.path.startswith("/api/v1/conversations/"):
            cid = self.path.rsplit("/", 1)[1]
            if _Stub.convs.pop(cid, None) is None:
                return self._json({"error": "not found"}, 404)
            return self._json({"ok": True})
        if self.path == "/api/v1/memory/4":
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def logged_in(self):
        api = HttpApi(self.base, device_key="dk_test_device_1")
        self.assertTrue(api.login("Asha", "good-key"))
        return api

    def test_login_refused_for_wrong_key(self):
        self.assertFalse(HttpApi(self.base, device_key="dk_test_device_1").login("Asha", "bad"))

    def test_calls_before_login_need_a_session(self):
        with self.assertRaises(ApiError) as ctx:
            HttpApi(self.base, device_key="dk_test_device_1").facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)

    def test_login_sends_key_only_in_body(self):
        self.logged_in()
        login = [s for s in _Stub.seen if s[1] == "/api/v1/login"][-1]
        self.assertEqual(login[2], "mahiki")
        self.assertNotIn("good-key", login[1])  # never in the URL

    def test_chat_maps_reply(self):
        reply = self.logged_in().chat("hello")
        self.assertEqual((reply.task_id, reply.specialist, reply.text), ("t1", "study", "hi"))
        self.assertEqual(reply.checks, ("ok",))

    def test_state_changing_calls_carry_the_csrf_header(self):
        api = self.logged_in()
        api.forget(4)
        api.decide(9, False)
        for method, _, header, *_ in _Stub.seen[-2:]:
            self.assertEqual(header, "mahiki", method)

    def test_facts_pending_plan_forget_and_decide(self):
        api = self.logged_in()
        self.assertEqual(api.facts()[0].text, "Likes maths")
        self.assertEqual(api.pending()[0].id, 9)
        self.assertEqual([(s.text, s.status) for s in api.plan("t")],
                         [("Read the goal", "done"), ("Draft", "running")])
        self.assertTrue(api.forget(4))
        self.assertTrue(api.decide(9, False))
        self.assertIn(("POST", "/api/v1/approvals/9", "mahiki", {"decision": "deny"}), _Stub.seen)

    def test_rules_round_trip_and_server_refusal_text(self):
        api = self.logged_in()
        self.assertEqual(api.get_rules(), "Answer in short bullets.")
        api.set_rules("Use Hinglish for chemistry.")
        self.assertEqual(api.get_rules(), "Use Hinglish for chemistry.")
        with self.assertRaises(ApiError) as ctx:
            api.set_rules("\n".join("x" for _ in range(201)))
        self.assertEqual(str(ctx.exception), "too many lines")
        self.assertEqual(ctx.exception.status, 400)

    def test_locked_name_gets_the_wait_message(self):
        with self.assertRaises(ApiError) as ctx:
            HttpApi(self.base, device_key="dk_test_device_1").login("Locked", "any")
        self.assertEqual(str(ctx.exception), LOCKED)
        self.assertEqual(ctx.exception.status, 429)

    def test_logout_ends_the_local_session_and_tells_the_server(self):
        api = self.logged_in()
        api.logout()
        self.assertTrue(_Stub.logged_out)
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)

    def test_conversation_routes_match_the_documented_shapes(self):
        api = self.logged_in()
        self.assertEqual([(c.id, c.title) for c in api.list_conversations()], [("c1", "Maths help")])
        new_id = api.new_conversation()
        self.assertTrue(new_id)
        lines = api.open_conversation("c1")
        self.assertEqual([(line.role, line.text) for line in lines], [("You", "hi"), ("Mahiki", "hello")])
        self.assertTrue(api.delete_conversation(new_id))
        self.assertFalse(api.delete_conversation("nope"))
        reply = api.chat("hello", "c1")
        self.assertEqual(reply.conversation_id, "c1")
        self.assertIn(("POST", "/api/v1/chat", "mahiki", {"message": "hello", "conversation": "c1"}), _Stub.seen)

    def test_status_is_read_from_the_documented_route(self):
        status = self.logged_in().status()
        self.assertTrue(status.server_up)
        self.assertTrue(status.ollama_reachable)
        self.assertEqual([(m.name, m.installed, m.pull) for m in status.models],
                         [("qwen3.5:9b", True, ""), ("phi4-mini", False, "ollama pull phi4-mini")])

    def test_gone_ids_return_false_not_errors(self):
        api = self.logged_in()
        self.assertFalse(api.forget(999))
        self.assertFalse(api.decide(77, False))

    def test_expired_token_ends_the_session(self):
        api = HttpApi(self.base, device_key="dk_test_device_1")
        api._token = "t_old"
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)
        self.assertEqual(api._token, "")

    def test_unreachable_server_gives_friendly_error(self):
        api = HttpApi("http://127.0.0.1:1", timeout=2, device_key="dk_test_device_1")
        api._token = "t_good"
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), "cannot reach the Mahiki server")


if __name__ == "__main__":
    unittest.main()
