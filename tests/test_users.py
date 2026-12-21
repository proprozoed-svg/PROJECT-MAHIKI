"""Named users: name rules, keys, login, tokens. Pipeline tests only: no model is called here."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.service import ApiError, Service
from mahiki.users import IDLE_TTL_S, TOKEN_TTL_S, LoginFailed, NameTaken, Users, UserError, normalize_name
from tests.support import good_responder


class NameRules(unittest.TestCase):
    def test_good_names_are_kept_and_tidied(self):
        self.assertEqual(normalize_name("  Prozoe   Kumar "), "Prozoe Kumar")
        self.assertEqual(normalize_name("Zoë"), "Zoë")
        self.assertEqual(normalize_name("a-b_c.d'e"), "a-b_c.d'e")

    def test_bad_names_are_refused(self):
        for bad in ["", "   ", "_x", " -x", "a" * 41, "a/b", "../x", "a\x00b", "<b>x</b>", None, 5]:
            with self.subTest(name=bad), self.assertRaises(UserError):
                normalize_name(bad)


class UsersAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "users.db"
        self.now = [1000.0]
        self.users = Users(self.path, clock=lambda: self.now[0])

    def tearDown(self):
        self.users.close()
        self.tmp.cleanup()

    def test_names_are_unique_ignoring_case_and_spacing(self):
        self.users.create("Prozoe")
        with self.assertRaises(NameTaken):
            self.users.create("  PROZOE ")

    def test_login_needs_name_and_key(self):
        user, key = self.users.create("Asha")
        token, got = self.users.login("Asha", key)
        self.assertEqual(got.id, user.id)
        self.assertTrue(token.startswith("t_"))
        with self.assertRaises(LoginFailed):
            self.users.login("Asha", "k_wrong")
        with self.assertRaises(LoginFailed):
            self.users.login("Asha", None)
        with self.assertRaises(LoginFailed):
            self.users.login("Nobody", key)  # same answer as a wrong key
        with self.assertRaises(LoginFailed):
            self.users.login(None, key)

    def test_key_is_stored_only_as_a_hash(self):
        _, key = self.users.create("Asha")
        self.users.db.commit()
        raw = self.path.read_bytes()
        self.assertNotIn(key.encode(), raw)
        check = sqlite3.connect(str(self.path))
        row = check.execute("SELECT key_hash FROM users").fetchone()
        check.close()
        self.assertEqual(len(row[0]), 64)

    def test_token_expires(self):
        user, key = self.users.create("Asha")
        token, _ = self.users.login("Asha", key)
        self.assertEqual(self.users.verify(token).id, user.id)
        self.now[0] += TOKEN_TTL_S + 1
        self.assertIsNone(self.users.verify(token))

    def test_unknown_token_is_refused(self):
        self.assertIsNone(self.users.verify("t_not_issued"))


class ServiceAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_create_then_login_gives_a_token_for_that_user(self):
        made = self.svc.create_user("Asha")
        self.assertEqual(made["user"]["name"], "Asha")
        login = self.svc.login("Asha", made["key"])
        user = self.svc.user_for_token(login["token"])
        self.assertEqual(user.id, made["user"]["id"])
        self.assertEqual(login["expires_in"], IDLE_TTL_S)

    def test_error_codes_for_name_and_login(self):
        self.svc.create_user("Asha")
        with self.assertRaises(ApiError) as taken:
            self.svc.create_user("asha")
        self.assertEqual(taken.exception.status, 409)
        with self.assertRaises(ApiError) as bad:
            self.svc.create_user("a/b")
        self.assertEqual(bad.exception.status, 400)
        with self.assertRaises(ApiError) as wrong:
            self.svc.login("Asha", "k_nope")
        self.assertEqual(wrong.exception.status, 401)

    def test_no_token_means_no_user(self):
        self.assertIsNone(self.svc.user_for_token(None))
        self.assertIsNone(self.svc.user_for_token(""))


if __name__ == "__main__":
    unittest.main()
