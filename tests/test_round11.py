"""Fixes from the attack round on the joined backend (docs/review/defence_break_report.md, round 11)."""
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.backup import create_backup, home_id, load_key, restore_backup
from mahiki.defence import RATE_LIMIT, Guard
from mahiki.entry_gate import EntryLimiter
from mahiki.notify_summary import clean
from mahiki.recovery import quarantine_logs
from mahiki.service import AUTH_LINES_PER_MINUTE, Service
from tests.support import good_responder


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.key = self.root / "home", load_key(None, create=True)

    def open(self):
        return Service(self.home, ScriptedModel(good_responder), journal_key=self.key)


class LogTests(Base):
    def test_a_ban_has_a_line_after_a_flood_of_failed_logins(self):
        svc = self.open()
        self.addCleanup(svc.close)
        for n in range(AUTH_LINES_PER_MINUTE + 5):
            svc._auth_fail("x", "login_failed", "wrong name or key")
        svc.security_event("banned", {"address": "203.0.113.5", "reason": "test"})
        self.assertIn("203.0.113.5", (self.home / "auth.jsonl").read_text())

    def test_the_home_keeps_its_id_through_a_recovery(self):
        svc = self.open()
        svc.create_user("Ana")
        before = home_id(self.home)
        auth = self.home / "auth.jsonl"
        auth.write_text("")
        quarantine_logs(self.home, self.key, "test")
        self.assertEqual(home_id(self.home), before)
        svc.close()

    def test_data_from_before_the_id_file_keeps_the_id_it_had(self):
        svc = self.open()
        svc.create_user("Ana")
        svc.close()
        (self.home / "home.id").unlink()
        before = home_id(self.home)
        self.open().close()
        self.assertEqual((self.home / "home.id").read_text().strip(), before)


class RestoreTests(Base):
    def test_bans_of_today_survive_a_restore(self):
        svc = self.open()
        svc.create_user("Ana")
        svc.close()
        archive = create_backup(self.home, self.root / "backups", key=self.key)
        guard = Guard(store=self.home / "bans.json")
        for _ in range(45):
            guard.refused("203.0.113.5", 404)
        self.assertTrue(guard.banned_for("203.0.113.5"))
        restore_backup(archive, self.home, overwrite=True, key=self.key)
        self.assertTrue(Guard(store=self.home / "bans.json").banned_for("203.0.113.5"))


class DeviceCountTests(unittest.TestCase):
    """The API counts a registered device under its own name, apart from the address it shares."""

    def test_a_device_has_its_own_rate_limit_and_its_own_guesses(self):
        guard, limiter = Guard(), EntryLimiter()
        refused = [guard.admit("device:abc") for _ in range(RATE_LIMIT + 1)]
        self.assertIsNone(refused[-2])
        self.assertIsNotNone(refused[-1])
        for _ in range(EntryLimiter.PER_ADDRESS):
            limiter.failed("203.0.113.5")
        self.assertTrue(limiter.locked("203.0.113.5"))
        self.assertFalse(limiter.locked("device:abc"))


class LinkTests(unittest.TestCase):
    def test_links_are_hidden_and_plain_text_is_not(self):
        for text in ("see http://evil.example/x", "go to evil.example now", "evil.example/a?b=c", "HXXP://a.b", "bit.ly/x1"):
            self.assertIn("[hidden]", clean(text, 160), text)
        for text in ("Buy milk. Then call Ben", "version 1.2 is ready", "at 5.30 pm", "50% done, e.g. two of four"):
            self.assertNotIn("[hidden]", clean(text, 160), text)


if __name__ == "__main__":
    unittest.main()
