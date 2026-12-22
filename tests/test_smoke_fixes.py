"""Bugs found by the live smoke test (docs/SMOKE_TEST.md), each with a test."""
import http.client
import json
import tempfile
import threading
import unittest

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.service import Service
from mahiki.templates import build_body
from tests.support import good_responder
from tests.support import device_headers

ADMIN = "adm_smoke_fix_admin_key_1234567890"


class KillSwitchNeedsOnlyTheAdminKey(unittest.TestCase):
    """Smoke test found: PUT /kill-switch answered 401 'log in first' to an admin with no session.
    The admin key is the gate, so no session is needed. A session without the key still gets 403."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.created = self.svc.create_user("Ann")
        self.token = self.svc.login("Ann", self.created["key"])["token"]
        self.server = make_server(self.svc, port=0, admin_key=ADMIN)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.svc.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, token=None, admin=None):
        headers = {"X-Requested-With": "mahiki", "Content-Type": "application/json"}
        headers.update(device_headers(self.svc, path, body, token))
        if token:
            headers["Authorization"] = "Bearer " + token
        if admin is not None:
            headers["X-Admin-Key"] = admin
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, "/api/v1" + path, body=json.dumps(body).encode() if body is not None else None,
                     headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def test_the_admin_key_alone_turns_the_switch_on_but_not_off(self):
        status, body = self.call("PUT", "/kill-switch", {"engaged": True}, admin=ADMIN)
        self.assertEqual(status, 200)
        self.assertTrue(body["engaged"])
        status, body = self.call("PUT", "/kill-switch", {"engaged": False}, admin=ADMIN)
        self.assertEqual(status, 403)  # off is for the server's own command line only
        self.assertTrue(self.svc.kill_status()["engaged"])

    def test_no_key_and_no_session_is_refused_with_403_not_401(self):
        status, _ = self.call("PUT", "/kill-switch", {"engaged": True})
        self.assertEqual(status, 403)

    def test_a_signed_in_user_without_the_key_still_cannot_turn_it_on(self):
        status, _ = self.call("PUT", "/kill-switch", {"engaged": True}, token=self.token)
        self.assertEqual(status, 403)
        self.assertFalse(self.svc.kill_status()["engaged"])

    def test_once_engaged_over_http_new_tasks_are_refused(self):
        self.call("PUT", "/kill-switch", {"engaged": True}, admin=ADMIN)
        status, _ = self.call("POST", "/tasks", build_body("list-windows", "Editor", False), token=self.token)
        self.assertEqual(status, 409)

    def test_reading_the_switch_still_needs_a_signed_in_user(self):
        status, _ = self.call("GET", "/kill-switch")
        self.assertEqual(status, 401)
        status, _ = self.call("GET", "/kill-switch", token=self.token)
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()


class TwoProcessesOneJournal(unittest.TestCase):
    """Smoke test found: the server and a CLI command each kept their own chain position for the same
    auth.jsonl, so the records they wrote broke the chain (doctor: 'chain broken'). Each append now
    reads the end of the file first."""

    def test_interleaved_writers_keep_one_intact_chain(self):
        from mahiki.journal import Journal, verify
        with tempfile.TemporaryDirectory() as root:
            path = f"{root}/auth.jsonl"
            server_side, cli_side = Journal(path), Journal(path)
            for i in range(20):
                (server_side if i % 2 == 0 else cli_side).append("who", "event_%d" % i)
            ok, count = verify(path)
            self.assertTrue(ok, f"chain broken after record {count}")
            self.assertEqual(count, 20)

    def test_a_long_line_is_read_back_whole(self):
        from mahiki.journal import Journal, verify
        with tempfile.TemporaryDirectory() as root:
            path = f"{root}/auth.jsonl"
            j = Journal(path)
            j.append("who", "first", reason="x" * 60)
            Journal(path).append("who", "second", reason="y" * 60)
            self.assertEqual(verify(path), (True, 2))
