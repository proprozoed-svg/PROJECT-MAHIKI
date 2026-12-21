"""Web UI routes: the page, chat, memory, plan, approvals, and the safety checks on every route."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.approvals import ApprovalQueue
from mahiki.memory import Memory
from mahiki.store import TaskStore
from mahiki.web import make_server
from mahiki.web_page import PAGE
from tests.support import good_responder, make_core


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.approvals = ApprovalQueue()
        cls.memory = Memory()
        core, _ = make_core(root, good_responder, store=TaskStore(":memory:"))
        core.memory = cls.memory
        cls.server = make_server(core, cls.memory, cls.approvals, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.memory.close()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"X-Requested-With": "mahiki"} if headers is None else headers
        if host is not None:
            hdrs = dict(hdrs, Host=host)
        payload = None
        if body is not None:
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            hdrs = dict(hdrs, **{"Content-Type": "application/json", "Content-Length": str(len(payload))})
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def jcall(self, method, path, body=None, **kw):
        status, data = self.call(method, path, body, **kw)
        return status, json.loads(data)

    # --- the page -----------------------------------------------------------

    def test_page_is_served_and_self_contained(self):
        status, data = self.call("GET", "/")
        self.assertEqual(status, 200)
        html = data.decode()
        self.assertIn('name="viewport"', html)
        self.assertIn('color-scheme" content="dark"', html)
        self.assertNotIn("<script src", html)
        self.assertNotIn("<link", html)
        self.assertNotIn("http://", html.replace("http://127.0.0.1", ""))  # no outside resources

    def test_page_never_builds_html_from_model_text(self):
        self.assertNotIn("innerHTML", PAGE)
        self.assertIn("textContent", PAGE)

    def test_security_headers_present(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("default-src 'self'", resp.getheader("Content-Security-Policy"))

    # --- safety checks --------------------------------------------------------

    def test_foreign_host_header_is_refused(self):
        status, _ = self.jcall("GET", "/api/memory", host="evil.example:8765")
        self.assertEqual(status, 403)

    def test_post_without_custom_header_is_refused(self):
        status, body = self.jcall("POST", "/api/chat", {"message": "hi"}, headers={})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "missing header")

    def test_oversized_body_is_refused(self):
        status, _ = self.jcall("POST", "/api/chat", b"x" * (16 * 1024 + 1))
        self.assertEqual(status, 413)

    def test_bad_json_is_refused(self):
        status, _ = self.jcall("POST", "/api/chat", b"{not json")
        self.assertEqual(status, 400)

    def test_non_text_message_is_refused(self):
        status, _ = self.jcall("POST", "/api/chat", {"message": 42})
        self.assertEqual(status, 400)

    def test_unknown_route_is_404(self):
        self.assertEqual(self.jcall("GET", "/api/nope")[0], 404)

    def test_server_only_binds_localhost(self):
        with self.assertRaises(ValueError):
            make_server(None, self.memory, self.approvals, host="0.0.0.0", port=0)

    # --- chat, plan, memory ----------------------------------------------------

    def test_chat_returns_reply_and_plan(self):
        status, reply = self.jcall("POST", "/api/chat", {"message": "explain photosynthesis"})
        self.assertEqual(status, 200)
        self.assertEqual(reply["state"], "done")
        self.assertTrue(reply["text"])
        self.assertEqual(len(reply["plan"]), 5)
        status, plan = self.jcall("GET", f"/api/tasks/{reply['task_id']}/plan")
        self.assertEqual(status, 200)
        self.assertEqual([s["state"] for s in plan["plan"]], ["done"] * 5)

    def test_plan_for_unknown_task_is_empty(self):
        status, plan = self.jcall("GET", "/api/tasks/" + "a" * 32 + "/plan")
        self.assertEqual((status, plan["plan"]), (200, []))

    def test_remember_then_forget_through_the_api(self):
        self.jcall("POST", "/api/chat", {"message": "remember my lab day is Friday"})
        status, facts = self.jcall("GET", "/api/memory")
        texts = [f["text"] for f in facts["facts"]]
        self.assertIn("my lab day is Friday", texts)
        fact_id = next(f["id"] for f in facts["facts"] if f["text"] == "my lab day is Friday")
        status, body = self.jcall("POST", "/api/memory/forget", {"id": fact_id})
        self.assertEqual((status, body["ok"]), (200, True))
        _, facts = self.jcall("GET", "/api/memory")
        self.assertNotIn("my lab day is Friday", [f["text"] for f in facts["facts"]])

    def test_forget_needs_a_number(self):
        status, _ = self.jcall("POST", "/api/memory/forget", {"id": "one"})
        self.assertEqual(status, 400)

    # --- approvals ------------------------------------------------------------

    def test_approval_is_denied_until_approved_then_used_once(self):
        args = {"cmd": "rm -rf /tmp/x"}
        self.assertFalse(self.approvals.approver("task-1", "shell.run", args))  # first ask: denied
        _, listing = self.jcall("GET", "/api/approvals")
        pending = [p for p in listing["pending"] if p["tool"] == "shell.run"]
        self.assertEqual(len(pending), 1)
        self.assertIn("rm -rf /tmp/x", pending[0]["action"])  # exact action is shown
        self.assertEqual(pending[0]["tier"], 3)

        status, body = self.jcall("POST", f"/api/approvals/{pending[0]['id']}", {"decision": "approve"})
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertTrue(self.approvals.approver("task-1", "shell.run", args))  # approved: runs once
        self.assertFalse(self.approvals.approver("task-1", "shell.run", args))  # used up: denied again

    def test_a_different_action_is_not_covered_by_an_approval(self):
        self.approvals.approver("task-2", "pkg.install", {"name": "left-pad"})
        req = [p for p in self.approvals.pending() if p.tool == "pkg.install"][0]
        self.approvals.decide(req.id, True)
        self.assertFalse(self.approvals.approver("task-2", "pkg.install", {"name": "evil-pkg"}))

    def test_deny_leaves_the_action_blocked(self):
        self.approvals.approver("task-3", "email.send", {"to": "x@example.com"})
        req = [p for p in self.approvals.pending() if p.tool == "email.send"][0]
        status, body = self.jcall("POST", f"/api/approvals/{req.id}", {"decision": "deny"})
        self.assertEqual(body["ok"], True)
        self.assertFalse(self.approvals.approver("task-3", "email.send", {"to": "x@example.com"}))

    def test_decision_must_be_approve_or_deny(self):
        status, _ = self.jcall("POST", "/api/approvals/1", {"decision": "maybe"})
        self.assertEqual(status, 400)

    def test_unknown_approval_is_404(self):
        status, body = self.jcall("POST", "/api/approvals/999999", {"decision": "approve"})
        self.assertEqual((status, body["ok"]), (404, False))


if __name__ == "__main__":
    unittest.main()
