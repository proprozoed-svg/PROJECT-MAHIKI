import tempfile
import unittest

from mahiki.notify import FakeNotifier
from tests.test_notify_calls import OWNER, env


class SecurityAlertTest(unittest.TestCase):
    def setup_notify(self, tmp, owner_contact="Asha"):
        texts = FakeNotifier()
        _, _, notify, clock = env(tmp, texts=texts)
        config = notify.config()
        config.owner_contact = owner_contact
        notify.config = lambda: config
        notify.resolve_user = lambda name: OWNER if name == "Asha" else None
        return notify, clock

    def test_ban_texts_the_owner_once_an_hour_without_the_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            notify, clock = self.setup_notify(tmp)
            event = {"kind": "banned", "address": "203.0.113.9"}
            self.assertEqual(notify.security_alert(event), "queued")
            self.assertEqual(notify.security_alert(event), "duplicate")
            row = notify.db.execute("SELECT body, owner FROM outbox").fetchone()
            self.assertEqual(row["owner"], OWNER)
            self.assertNotIn("203.0.113.9", row["body"])
            clock.now += 3600
            self.assertEqual(notify.security_alert(event), "queued")

    def test_unban_and_missing_owner_send_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            notify, _ = self.setup_notify(tmp)
            self.assertEqual(notify.security_alert({"kind": "unbanned"}), "ignored")
            notify, _ = self.setup_notify(tmp, owner_contact=None)
            self.assertEqual(notify.security_alert({"kind": "banned"}), "no_contact")


if __name__ == "__main__":
    unittest.main()
