"""Tests for the second review of PR #12: lockout flooding, upgrades from the old schema,
admin attempt limits, and the minimum admin key length.
"""
import hashlib
import http.client
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import ADMIN_LOCK_S, ADMIN_MAX_ADDRESSES, AdminGate, make_server
from mahiki.__main__ import main
from mahiki.service import ApiError, Service
from mahiki.users import LOCK_S, LockedOut, LoginFailed, Users
from tests.support import good_responder
from tests.support import device_headers

LONG_KEY = "adm_long_enough_key_12345"


class LockoutFlood(unittest.TestCase):
    def fail(self, users, name, times=1):
        for _ in range(times):
            try:
                users.login(name, "k_wrong")
            except (LoginFailed, LockedOut):
                pass

    def locked(self, users, name):
        try:
            users.login(name, "k_wrong")
        except LockedOut:
            return True
        except LoginFailed:
            return False
        return False

    def test_a_flood_of_other_names_cannot_clear_a_victims_lock(self):
        with tempfile.TemporaryDirectory() as root, mock.patch("mahiki.users.MAX_TRACKED", 5):
            users = Users(Path(root) / "u.db")
            self.fail(users, "Victim", times=5)  # victim is locked
            self.assertTrue(self.locked(users, "Victim"))
            for i in range(20):
                self.fail(users, f"flood{i:02d}")  # others try to push the victim's record out
            self.assertTrue(self.locked(users, "Victim"))  # still locked: locked records are never evicted
            users.close()

    def test_when_every_slot_is_locked_new_names_are_refused_not_tracked(self):
        with tempfile.TemporaryDirectory() as root, mock.patch("mahiki.users.MAX_TRACKED", 3):
            users = Users(Path(root) / "u.db")
            for name in ("A", "B", "C"):
                self.fail(users, name, times=5)  # three locked names fill the table
            with self.assertRaises(LockedOut):
                users.login("Newcomer", "k_wrong")  # refused for now, not silently untracked
            self.assertLessEqual(len(users._fails), 3)
            users.close()

    def test_unlocked_records_are_evicted_oldest_first(self):
        now = [1000.0]
        with tempfile.TemporaryDirectory() as root, mock.patch("mahiki.users.MAX_TRACKED", 3):
            users = Users(Path(root) / "u.db", clock=lambda: now[0])
            for name in ("old1", "old2", "old3"):
                now[0] += 1
                self.fail(users, name)
            now[0] += 1
            self.fail(users, "new")  # table full of unlocked records: the oldest goes
            self.assertNotIn("old1", users._fails)
            self.assertIn("new", users._fails)
            users.close()


class UpgradeFromOldSchema(unittest.TestCase):
    OLD_SCHEMA = """
        CREATE TABLE users (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            key_hash TEXT NOT NULL,
            created REAL NOT NULL
        );
    """

    def make_old_database(self, path, name, key):
        db = sqlite3.connect(str(path))
        db.executescript(self.OLD_SCHEMA)
        db.execute(
            "INSERT INTO users (id, name, name_key, key_hash, created) VALUES (?, ?, ?, ?, ?)",
            ("a" * 32, name, name.casefold(), hashlib.sha256(key.encode()).hexdigest(), 1.0),
        )
        db.commit()
        db.close()

    def test_an_old_database_gets_the_new_column_and_login_still_works(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "users.db"
            self.make_old_database(path, "Asha", "k_old_key_value")
            users = Users(path)
            columns = {r["name"] for r in users.db.execute("PRAGMA table_info(users)")}
            self.assertIn("session_gen", columns)
            token, user = users.login("Asha", "k_old_key_value")  # no 'no such column' error
            self.assertEqual(user.name, "Asha")
            self.assertEqual(users.verify(token).name, "Asha")
            users.close()

    def test_reset_works_on_an_upgraded_database(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "users.db"
            self.make_old_database(path, "Asha", "k_old_key_value")
            users = Users(path)
            token, _ = users.login("Asha", "k_old_key_value")
            _, new_key = users.reset_key("Asha")
            self.assertIsNone(users.verify(token))
            new_token, _ = users.login("Asha", new_key)  # the new key works after the upgrade
            self.assertEqual(users.verify(new_token).name, "Asha")
            users.close()

    def test_the_service_runs_on_an_upgraded_root(self):
        with tempfile.TemporaryDirectory() as root:
            self.make_old_database(Path(root) / "users.db", "Asha", "k_old_key_value")
            svc = Service(root, ScriptedModel(good_responder))
            token = svc.login("Asha", "k_old_key_value")["token"]
            user = svc.user_for_token(token)
            self.assertEqual(svc.chat(user, "explain what a verb is")["state"], "done")
            svc.close()


class AdminLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.server = make_server(cls.svc, port=0, admin_key=LONG_KEY)
        cls.now = [5000.0]
        cls.server.admin_gate = AdminGate(clock=lambda: cls.now[0])
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def post(self, name, admin):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(
            "POST", "/api/v1/users", body=json.dumps({"name": name}).encode(),
            headers={"X-Requested-With": "mahiki", "X-Admin-Key": admin, "Content-Type": "application/json",
                     **device_headers(self.svc)},
        )
        resp = conn.getresponse()
        status = resp.status
        resp.read()
        conn.close()
        return status

    def test_five_wrong_admin_keys_lock_that_address_for_wrong_keys(self):
        for i in range(5):
            self.assertEqual(self.post(f"Wrong{i}", "adm_wrong_key_xxxxxxxxxxx"), 403)
        self.assertEqual(self.post("Guess", "adm_wrong_key_xxxxxxxxxxx"), 429)

    def test_the_right_key_still_works_from_a_locked_address(self):
        for i in range(5):
            self.post(f"Bad{i}", "adm_wrong_key_xxxxxxxxxxx")
        self.assertEqual(self.post("Owner", LONG_KEY), 201)

    def test_the_lock_lifts_after_fifteen_minutes(self):
        for i in range(5):
            self.post(f"Bad{i}", "adm_wrong_key_xxxxxxxxxxx")
        self.now[0] += ADMIN_LOCK_S + 1
        self.assertEqual(self.post("Guess", "adm_wrong_key_xxxxxxxxxxx"), 403)

    def test_a_locked_address_does_not_block_other_addresses(self):
        gate = AdminGate(clock=lambda: 0.0)
        for _ in range(5):
            gate.failed("10.0.0.1")
        self.assertTrue(gate.locked("10.0.0.1"))
        self.assertFalse(gate.locked("10.0.0.2"))

    def test_a_flood_of_addresses_cannot_grow_the_table_past_its_cap(self):
        gate = AdminGate(clock=lambda: 0.0)
        for i in range(ADMIN_MAX_ADDRESSES + 50):
            gate.failed(f"10.1.{i // 256}.{i % 256}")
        self.assertLessEqual(len(gate._recs), ADMIN_MAX_ADDRESSES)

    def test_admin_gate_locks_one_address_and_not_another(self):
        now = [0.0]
        gate = AdminGate(clock=lambda: now[0])
        for _ in range(5):
            gate.failed("10.0.0.5")
        self.assertTrue(gate.locked("10.0.0.5"))
        self.assertFalse(gate.locked("10.0.0.9"))
        gate.succeeded("10.0.0.5")
        self.assertFalse(gate.locked("10.0.0.5"))

    def test_admin_gate_counts_failures_only_within_its_window(self):
        now = [0.0]
        gate = AdminGate(clock=lambda: now[0])
        for _ in range(4):
            gate.failed()
        now[0] += 601  # the window has passed
        gate.failed()
        self.assertFalse(gate.locked())


class AdminKeyLength(unittest.TestCase):
    def test_a_short_admin_key_is_refused_at_startup(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            with self.assertRaises(ValueError) as err:
                make_server(svc, port=0, admin_key="short-key")
            self.assertIn("20 characters", str(err.exception))
            svc.close()

    def test_the_cli_refuses_a_short_admin_key(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
            os.environ, {"MAHIKI_HOME": root, "MAHIKI_ADMIN_KEY": "short-key"}
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["serve", "--port", "0"])
            self.assertEqual(code, 2)
            self.assertIn("Refusing to start", out.getvalue())

    def test_a_long_enough_key_is_accepted(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            make_server(svc, port=0, admin_key=LONG_KEY).server_close()
            svc.close()


if __name__ == "__main__":
    unittest.main()
