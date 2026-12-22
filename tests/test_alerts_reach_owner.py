"""An attack on the real server ends as a text to the owner: guard, journal, outbox and sender together."""
import contextlib
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.__main__ import _owner_alert
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.notify import CONFIG_NAME, FakeNotifier, NotifyConfig
from mahiki.notify_store import Contact
from mahiki.service import Service
from tests.support import good_responder

PHONE = "+919812345678"
ATTACKER = "203.0.113.9"


class AlertsReachOwner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder), journal_key=b"k" * 32)
        self.addCleanup(self.svc.close)
        self.phone = FakeNotifier()
        config = NotifyConfig(enabled=True, adapters={"android_sms": self.phone}, owner_contact="Asha")
        self.svc.notify.config = lambda: config
        self.owner = self.svc.create_user("Asha")["user"]["id"]
        # Quiet hours are off here (same start and end), so the text goes out at once.
        self.svc.notify.contacts.set(self.owner, Contact(phone=PHONE, enabled=True, quiet_start="00:00",
                                                         quiet_end="00:00"))
        self.svc.on_alert = lambda event: _owner_alert(self.svc, event)  # the line `serve` uses

    def serve(self, **kwargs):
        server = make_server(self.svc, port=0, trusted_proxies=("127.0.0.1",), **kwargs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def probe(self, port, path):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", path, headers={"X-Forwarded-For": ATTACKER, "X-Requested-With": "mahiki"})
            reply = conn.getresponse()
            reply.read()
            return reply.status
        finally:
            conn.close()

    def attack(self, port):
        with contextlib.redirect_stderr(io.StringIO()):
            for n in range(200):
                self.probe(port, f"/wp-admin/{n}.php")
                if any(r["event"] == "security_banned" for r in self.journal()):
                    return
        self.fail("the attacker was never banned")

    def journal(self):
        lines = Path(self.svc.auth_journal.path).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_a_ban_is_texted_to_the_owner_once(self):
        port = self.serve()
        self.attack(port)
        self.assertEqual(self.probe(port, "/api/v1/health"), 429)
        self.assertEqual(self.svc.notify.flush()["sent"], 1)
        (number, text), = self.phone.sent
        self.assertEqual(number, PHONE)
        self.assertIn("suspicious", text)
        self.assertNotIn(ATTACKER, text)
        self.svc.security_event("banned", {"address": "203.0.113.10"})  # a second attacker in the same hour
        self.svc.notify.flush()
        self.assertEqual(len(self.phone.sent), 1)

    def test_an_unusable_journal_does_not_stop_the_text(self):
        def broken(*_, **__):
            raise OSError("disk full")
        self.svc.auth_journal.append = broken
        with contextlib.redirect_stderr(io.StringIO()):
            self.svc.security_event("banned", {"address": ATTACKER})
        self.assertEqual(self.svc.notify.flush()["sent"], 1)

    def test_a_broken_notify_file_costs_the_text_and_nothing_else(self):
        del self.svc.notify.config
        path = Path(self.tmp.name) / CONFIG_NAME
        path.write_text("{not json", encoding="utf-8")
        os.chmod(path, 0o600)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.svc.security_event("banned", {"address": ATTACKER})
        self.assertIn("ALERT banned", err.getvalue())
        self.assertFalse(self.svc.is_notify_owner(self.svc.find_user("Asha")))

    def test_critical_heat_and_locked_approvals_have_a_text(self):
        self.assertTrue(self.svc.notify.thermal_alert())
        self.assertFalse(self.svc.notify.thermal_alert(), "once an hour")
        self.assertEqual(self.svc.notify.urgent(self.owner, "approval_locked", "x"), "no_call")  # calls are off

    def test_the_kill_switch_reports_each_stopped_task_and_does_not_deadlock(self):
        body = {"goal": "look", "steps": [{"tool": "fs.read", "args": {"path": "a.txt"}}], "grants": ["fs.read"]}
        user = self.svc.find_user("Asha")
        self.svc.create_task(user, body)
        self.svc.kill_set_global(True, "test")
        self.svc.kill_set_global(True, "test")  # nothing left to stop: the owner still hears about it
        kinds = [r[0] for r in self.svc.notify.db.execute("SELECT kind FROM outbox ORDER BY kind")]
        self.assertEqual(kinds, ["kill_switch_idle", "task_summary"])

    def test_deleting_an_account_removes_its_messages(self):
        ravi = self.svc.create_user("Ravi")["user"]["id"]
        self.svc.notify.contacts.set(ravi, Contact(phone="+919800000001", enabled=True))
        self.assertEqual(self.svc.notify.enqueue(ravi, "d1", "test", "hello"), "queued")
        self.svc.delete_user("Ravi", "Ravi")
        self.assertEqual(self.svc.notify.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)

    def test_a_planted_trigger_in_the_outbox_is_refused(self):
        self.svc.notify.db.execute("CREATE TRIGGER t AFTER INSERT ON outbox BEGIN DELETE FROM outbox; END")
        self.svc.notify.db.commit()
        with self.assertRaises(ValueError):
            Service(self.tmp.name, ScriptedModel(good_responder), journal_key=b"k" * 32)


if __name__ == "__main__":
    unittest.main()
