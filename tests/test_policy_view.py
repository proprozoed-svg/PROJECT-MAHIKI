"""GET /api/v1/policy (plain-word rules, signed-in user only, read-only) and the version on GET /api/v1/status."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest

from mahiki import __version__
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.service import Service
from tests.support import device_headers


def _model(system, messages):
    return "ok"


class PolicyViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(_model))
        cls.ana, cls.ana_key = cls.svc.users.create("Ana")
        cls.ben, cls.ben_key = cls.svc.users.create("Ben")
        cls.cy, cls.cy_key = cls.svc.users.create("Cy")
        (cls.svc.workspaces.root / cls.ana.id).mkdir(parents=True, exist_ok=True)
        (cls.svc.workspaces.root / cls.ana.id / "policy.json").write_text(
            json.dumps({"version": 1, "deny_tools": ["net.fetch"], "ask_tiers": [2]}), encoding="utf-8")
        (cls.svc.workspaces.root / cls.ben.id).mkdir(parents=True, exist_ok=True)
        (cls.svc.workspaces.root / cls.ben.id / "policy.json").write_text("{not json", encoding="utf-8")
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def get(self, path, token=None, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"X-Requested-With": "mahiki", **device_headers(self.svc, token=token)}
        if token:
            headers["Authorization"] = "Bearer " + token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "Content-Length": str(len(payload))})
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def token(self, name, key):
        return self.svc.login(name, key)["token"]

    def test_user_sees_their_own_rules_in_plain_words(self):
        status, data = self.get("/api/v1/policy", self.token("Ana", self.ana_key))
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(body["state"], "ok")
        text = " ".join(body["rules"])
        self.assertIn("net.fetch", text)
        self.assertIn("tier 2", text)

    def test_another_user_never_sees_these_rules(self):
        status, data = self.get("/api/v1/policy", self.token("Cy", self.cy_key))
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(body["state"], "none")
        self.assertNotIn("net.fetch", json.dumps(body))

    def test_invalid_file_is_reported_with_no_rules(self):
        status, data = self.get("/api/v1/policy", self.token("Ben", self.ben_key))
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(body["state"], "invalid")
        self.assertEqual(body["rules"], [])
        self.assertTrue(body["problem"])
        self.assertNotIn(self.tmp.name, json.dumps(body))  # no server paths

    def test_no_token_is_refused(self):
        status, _ = self.get("/api/v1/policy")
        self.assertEqual(status, 401)

    def test_route_is_read_only(self):
        status, _ = self.get("/api/v1/policy", self.token("Ana", self.ana_key), method="PUT", body={"x": 1})
        self.assertIn(status, (404, 405))
        status, _ = self.get("/api/v1/policy", self.token("Ana", self.ana_key), method="POST", body={})
        self.assertIn(status, (404, 405))
        self.assertIn("net.fetch", (self.svc.workspaces.root / self.ana.id / "policy.json").read_text())

    def test_status_reports_version(self):
        status, data = self.get("/api/v1/status", self.token("Ana", self.ana_key))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["version"], __version__)


if __name__ == "__main__":
    unittest.main()
