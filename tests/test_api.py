"""HTTP contract tests for API v1: routes, login, security checks, and no web page."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.service import Service
from tests.support import good_responder
from tests.support import device_headers


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        made = cls.svc.create_user("Asha")  # users are made locally; HTTP creation is off by default
        cls.key = made["key"]
        cls.token = cls.call_json("POST", "/api/v1/login", {"name": "Asha", "key": cls.key})[1]["token"]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    @classmethod
    def call(cls, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        hdrs = {"X-Requested-With": "mahiki"} if headers is None else dict(headers)
        bearer = (hdrs.get("Authorization") or "")[7:] or None
        hdrs.update(device_headers(cls.svc, path, body, bearer))
        if host is not None:
            hdrs["Host"] = host
        payload = None
        if body is not None:
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            hdrs.update({"Content-Type": "application/json", "Content-Length": str(len(payload))})
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    @classmethod
    def call_json(cls, method, path, body=None, headers=None, host=None, token=None):
        hdrs = {"X-Requested-With": "mahiki"} if headers is None else dict(headers)
        if token:
            hdrs["Authorization"] = "Bearer " + token
        status, data, _ = cls.call(method, path, body, hdrs, host)
        return status, json.loads(data) if data else None

    def auth(self, method, path, body=None):
        return self.call_json(method, path, body, token=self.token)

    # --- routes -------------------------------------------------------------

    def test_health_needs_no_token(self):
        status, body = self.call_json("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def test_me_returns_the_logged_in_user(self):
        status, body = self.auth("GET", "/api/v1/me")
        self.assertEqual(status, 200)
        self.assertEqual(body["user"]["name"], "Asha")

    def test_chat_returns_the_reply_shape(self):
        status, body = self.auth("POST", "/api/v1/chat", {"message": "write a function add in python"})
        self.assertEqual(status, 200)
        for key in ("task_id", "specialist", "state", "text", "checks", "plan"):
            self.assertIn(key, body)
        self.assertEqual(body["specialist"], "coder")
        status, plan = self.auth("GET", f"/api/v1/tasks/{body['task_id']}/plan")
        self.assertEqual(status, 200)
        self.assertEqual(len(plan["plan"]), 5)

    def test_memory_list_and_delete(self):
        self.auth("POST", "/api/v1/chat", {"message": "remember the bus pass is blue"})
        status, body = self.auth("GET", "/api/v1/memory")
        self.assertEqual(status, 200)
        fact_id = body["facts"][-1]["id"]
        status, body = self.call_json("DELETE", f"/api/v1/memory/{fact_id}", token=self.token)
        self.assertEqual((status, body), (200, {"ok": True}))
        status, _ = self.call_json("DELETE", f"/api/v1/memory/{fact_id}", token=self.token)
        self.assertEqual(status, 404)

    def test_settings_round_trip(self):
        status, body = self.auth("PUT", "/api/v1/settings", {"rules": "Keep it short."})
        self.assertEqual(status, 200)
        status, body = self.auth("GET", "/api/v1/settings")
        self.assertEqual(body["rules"], "Keep it short.")
        status, _ = self.auth("PUT", "/api/v1/settings", {"other": 1})
        self.assertEqual(status, 400)

    def test_approvals_list_and_decide_routes_exist(self):
        status, body = self.auth("GET", "/api/v1/approvals")
        self.assertEqual((status, body), (200, {"pending": []}))
        status, _ = self.auth("POST", "/api/v1/approvals/999", {"decision": "deny"})
        self.assertEqual(status, 404)
        status, _ = self.auth("POST", "/api/v1/approvals/999", {"decision": "approve"})
        self.assertEqual(status, 403)  # approving needs the key again, checked before the id
        status, _ = self.auth("POST", "/api/v1/approvals/1", {"decision": "maybe"})
        self.assertEqual(status, 400)

    # --- login and tokens ----------------------------------------------------

    def test_login_with_wrong_key_is_401(self):
        status, body = self.call_json("POST", "/api/v1/login", {"name": "Asha", "key": "k_bad"})
        self.assertEqual(status, 401)
        status2, body2 = self.call_json("POST", "/api/v1/login", {"name": "Zed", "key": "k_bad"})
        self.assertEqual((status2, body2), (status, body))  # same answer: names cannot be probed

    def test_routes_need_a_token(self):
        self.assertEqual(self.call_json("GET", "/api/v1/me")[0], 401)
        self.assertEqual(self.call_json("GET", "/api/v1/memory", token="t_fake")[0], 401)

    def test_http_user_creation_is_off_by_default_and_answers_the_same_for_every_name(self):
        taken = self.call_json("POST", "/api/v1/users", {"name": "Asha"})
        new = self.call_json("POST", "/api/v1/users", {"name": "Zed"})
        bad = self.call_json("POST", "/api/v1/users", {"name": "a/b"})
        self.assertEqual(taken, new)
        self.assertEqual(bad, new)
        self.assertEqual(new[0], 403)

    # --- security checks ----------------------------------------------------

    def test_foreign_host_header_is_refused(self):
        status, _ = self.call_json("GET", "/api/v1/health", host="evil.example:8765")
        self.assertEqual(status, 403)

    def test_post_without_custom_header_is_refused(self):
        status, _ = self.call_json("POST", "/api/v1/chat", {"message": "hi"}, headers={}, token=self.token)
        self.assertEqual(status, 403)

    def test_oversized_body_is_refused(self):
        status, _ = self.call_json("POST", "/api/v1/chat", b"x" * (16 * 1024 + 1), token=self.token)
        self.assertEqual(status, 413)

    def test_bad_json_and_non_object_are_400(self):
        self.assertEqual(self.call_json("POST", "/api/v1/chat", b"{nope", token=self.token)[0], 400)
        self.assertEqual(self.call_json("POST", "/api/v1/chat", b"[1]", token=self.token)[0], 400)

    def test_chat_message_limit(self):
        status, _ = self.auth("POST", "/api/v1/chat", {"message": "x" * 4001})
        self.assertEqual(status, 400)

    def test_no_cors_header_is_ever_sent(self):
        _, _, resp = self.call("GET", "/api/v1/health")
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_error_body_never_echoes_request_content(self):
        status, body = self.auth("POST", "/api/v1/chat", {"message": 5})
        self.assertEqual(status, 400)
        self.assertNotIn("5", body["error"].replace("4000", ""))

    def test_unknown_path_and_wrong_method(self):
        self.assertEqual(self.call_json("GET", "/api/v1/nope", token=self.token)[0], 404)
        self.assertEqual(self.call_json("PATCH", "/api/v1/me", token=self.token)[0], 405)

    # --- the old web page is gone ---------------------------------------------

    def test_root_is_json_not_a_web_page(self):
        status, data, resp = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("application/json", resp.getheader("Content-Type"))
        self.assertNotIn(b"<html", data.lower())

    def test_web_page_module_is_removed(self):
        self.assertFalse(Path(__file__).resolve().parent.parent.joinpath("mahiki", "web_page.py").exists())

    def test_non_loopback_bind_needs_explicit_allow(self):
        with self.assertRaises(ValueError):
            make_server(self.svc, host="0.0.0.0", port=0)


if __name__ == "__main__":
    unittest.main()
