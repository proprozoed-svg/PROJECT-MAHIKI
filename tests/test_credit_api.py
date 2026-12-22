"""Credit through the service and the API: each user sees only their own balance; the route is read-only;
the audit summary carries the balance; the owner's top-up is the only way money comes in."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.credit import Credit, save_rules, Rules
from mahiki.service import Service
from tests.support import device_headers


def _model(system, messages):
    return "ok"


class CreditApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(_model))
        cls.ana, cls.ana_key = cls.svc.users.create("Ana")
        cls.ben, cls.ben_key = cls.svc.users.create("Ben")
        Credit(cls.svc.workspaces.root / cls.ana.id).topup(50000, "gift card")
        Credit(cls.svc.workspaces.root / cls.ben.id).topup(1000, "gift card")
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def request(self, method, path, token=None, body=None):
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

    def test_each_user_sees_only_their_own_balance(self):
        ana = self.svc.login("Ana", self.ana_key)["token"]
        ben = self.svc.login("Ben", self.ben_key)["token"]
        status, data = self.request("GET", "/api/v1/credit", ana)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["balance_paise"], 50000)
        status, data = self.request("GET", "/api/v1/credit", ben)
        self.assertEqual(json.loads(data)["balance_paise"], 1000)
        self.assertNotIn("50000", data.decode())

    def test_no_token_is_refused(self):
        self.assertEqual(self.request("GET", "/api/v1/credit")[0], 401)

    def test_the_route_cannot_add_money_or_change_rules(self):
        ana = self.svc.login("Ana", self.ana_key)["token"]
        for method in ("POST", "PUT", "DELETE"):
            status, _ = self.request(method, "/api/v1/credit", ana, body={"amount_paise": 999999})
            self.assertIn(status, (404, 405), method)
        self.assertEqual(Credit(self.svc.workspaces.root / self.ana.id).balance(), 50000)

    def test_view_shows_rules_and_low_flag(self):
        ana_folder = self.svc.workspaces.root / self.ana.id
        save_rules(ana_folder, Rules(order_cap=8000, daily_cap=50000, auto_approve=500, low_balance=60000))
        ana = self.svc.login("Ana", self.ana_key)["token"]
        body = json.loads(self.request("GET", "/api/v1/credit", ana)[1])
        self.assertEqual(body["rules"]["order_cap"], 8000)
        self.assertTrue(body["low"])
        self.assertTrue(body["chain_ok"])

    def test_a_tampered_ledger_is_caught_when_the_server_starts(self):
        import sqlite3
        from mahiki import credit as credit_mod
        dee, _ = self.svc.users.create("Dee")  # its own user: the shared fixtures must stay intact
        folder = self.svc.workspaces.root / dee.id
        Credit(folder).topup(10000)
        conn = sqlite3.connect(folder / credit_mod.DB_FILE)
        conn.execute("UPDATE ledger SET amount = amount + 99999 WHERE seq = 1")
        conn.commit()
        conn.close()
        fresh = Service(self.tmp.name, ScriptedModel(_model))  # a restart: workspaces open again
        try:
            with fresh.workspaces.locked(dee.id):
                pass
            self.assertIsNotNone(Credit(folder).frozen())
        finally:
            fresh.close()

    def test_audit_summary_carries_the_balance_for_the_owner_only(self):
        ben_summary = self.svc.audit_summary(self.ben)
        self.assertEqual(ben_summary["credit"]["balance_paise"], 1000)
        self.assertNotIn("50000", json.dumps(ben_summary))


if __name__ == "__main__":
    unittest.main()
