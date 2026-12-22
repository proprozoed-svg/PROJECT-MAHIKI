"""GET /api/v1/notify/contacts: owner only, last four digits of each phone, nothing else private."""
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.notify import CONFIG_NAME
from mahiki.notify_store import Contact
from mahiki.service import Service
from tests.support import device_headers, good_responder

PHONE = "+919812345678"


class NotifyContactsRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cfg = root / CONFIG_NAME
        cfg.write_text(json.dumps({"owner_contact": "Asha"}), encoding="utf-8")
        os.chmod(cfg, 0o600)
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        asha = cls.svc.create_user("Asha")
        ravi = cls.svc.create_user("Ravi")
        cls.svc.notify.contacts.set(asha["user"]["id"],
                                    Contact(phone=PHONE, enabled=True, channel="whatsapp", language="hi",
                                            quiet_start="22:00", quiet_end="07:00", utc_offset_min=330,
                                            call_enabled=True, calls_respect_quiet=True))
        cls.asha_token = cls.login("Asha", asha["key"])
        cls.ravi_token = cls.login("Ravi", ravi["key"])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    @classmethod
    def login(cls, name, key):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        conn.request("POST", "/api/v1/login", body=json.dumps({"name": name, "key": key}),
                     headers={"X-Requested-With": "mahiki", "Content-Type": "application/json",
                              **device_headers(cls.svc, "/login", {"name": name})})
        data = json.loads(conn.getresponse().read())
        conn.close()
        return data["token"]

    def get(self, token):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"X-Requested-With": "mahiki", **device_headers(self.svc, token=token)}
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request("GET", "/api/v1/notify/contacts", headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def test_the_owner_gets_the_family_settings_with_only_the_last_four_digits(self):
        status, raw = self.get(self.asha_token)
        self.assertEqual(status, 200)
        self.assertNotIn(b"9812345678", raw, "the full phone number must never be sent")
        body = json.loads(raw)
        asha = next(c for c in body["contacts"] if c["name"] == "Asha")
        self.assertEqual(asha["phone_tail"], "5678")
        self.assertEqual((asha["channel"], asha["language"], asha["quiet_start"]), ("whatsapp", "hi", "22:00"))
        self.assertTrue(asha["calls"] and asha["calls_respect_quiet"] and asha["enabled"])

    def test_the_reply_has_only_the_listed_fields(self):
        _, raw = self.get(self.asha_token)
        for c in json.loads(raw)["contacts"]:
            self.assertEqual(set(c), {"name", "enabled", "channel", "phone_tail", "language", "quiet_start",
                                      "quiet_end", "calls", "calls_respect_quiet"})

    def test_another_family_member_is_refused(self):
        status, raw = self.get(self.ravi_token)
        self.assertEqual(status, 403)
        self.assertNotIn(b"5678", raw)

    def test_no_token_is_refused(self):
        status, _ = self.get("")
        self.assertIn(status, (401, 403))

    def test_without_an_owner_nobody_can_read_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, ScriptedModel(good_responder))
            svc.create_user("Asha")
            self.assertFalse(svc.is_notify_owner(svc.find_user("Asha")))


if __name__ == "__main__":
    unittest.main()
