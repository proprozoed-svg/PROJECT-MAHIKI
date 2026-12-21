"""Backend interface tests. No Qt needed. HttpApi is tested against a small local stub server."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mahiki_desktop.api import ApiError, HttpApi, MockApi, parse_plan_line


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
        self.assertTrue(api.decide(pending[0].id, True))
        self.assertEqual(api.pending(), [])
        self.assertEqual(len(api.plan(reply.task_id)), 5)

    def test_empty_message_is_rejected(self):
        self.assertEqual(MockApi().chat("   ").state, "rejected")


class _Stub(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        return

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        _Stub.seen.append(("GET", self.path, self.headers.get("X-Requested-With")))
        if self.path == "/api/memory":
            return self._json({"facts": [{"id": 4, "text": "Likes maths", "source": "user"}]})
        if self.path == "/api/approvals":
            return self._json({"pending": [{"id": 9, "task_id": "t", "tool": "fs.write", "tier": 3, "action": "write a.txt"}]})
        if self.path.startswith("/api/tasks/") and self.path.endswith("/plan"):
            return self._json({"plan": [{"text": "Read", "status": "done"}, "[running] Draft"]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Stub.seen.append(("POST", self.path, body))
        if self.path == "/api/chat":
            return self._json({"task_id": "t1", "specialist": "study", "state": "done", "text": "hi",
                               "checks": ["ok"], "plan": ["[done] Read"]})
        self._json({"ok": True})


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.api = HttpApi(f"http://127.0.0.1:{cls.server.server_port}", user_name="Asha")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_chat_maps_reply(self):
        reply = self.api.chat("hello")
        self.assertEqual((reply.task_id, reply.specialist, reply.text), ("t1", "study", "hi"))
        self.assertEqual(reply.checks, ("ok",))

    def test_requests_carry_the_csrf_header(self):
        self.api.facts()
        self.assertTrue(all(h == "mahiki" for _, _, h in [s for s in _Stub.seen if s[0] == "GET"]))

    def test_facts_pending_plan_and_decide(self):
        self.assertEqual(self.api.facts()[0].text, "Likes maths")
        self.assertEqual(self.api.pending()[0].id, 9)
        steps = self.api.plan("t")
        self.assertEqual([s.status for s in steps], ["done", "running"])
        self.assertTrue(self.api.decide(9, False))
        self.assertIn(("POST", "/api/approvals/9", {"decision": "deny"}), _Stub.seen)

    def test_unreachable_server_gives_friendly_error(self):
        api = HttpApi("http://127.0.0.1:1", timeout=2)
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), "cannot reach the Mahiki server")


if __name__ == "__main__":
    unittest.main()
