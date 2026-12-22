"""User management: list, disable and enable, delete with a typed confirmation.

Checks: disabled users cannot log in and lose their sessions at once, data is kept on disable,
delete wipes the user's folder and nothing else, the journal records the event without the name,
and a deleted user's open work cannot bring their folder back.
"""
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
from mahiki.__main__ import main
from mahiki.api import make_server
from mahiki.backup import load_key
from mahiki.service import ApiError, Service
from mahiki.users import Users
from mahiki.workspace import UserGone
from tests.support import good_responder
from tests.support import device_headers

ADMIN = "adm_user_admin_test_key_1234567"
DISTINCT = "Zelda Probe Person"  # a name that must never appear in the journal


def make_service(root):
    # Signed journals, as the command line opens them, because some tests go on to use it on this folder.
    return Service(root, ScriptedModel(good_responder), journal_key=load_key(None, create=True))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.svc = make_service(self.root)
        self.ann = self.svc.create_user("Ann")
        self.bob = self.svc.create_user(DISTINCT)
        self.ann_s = self.svc.login("Ann", self.ann["key"])
        self.bob_s = self.svc.login(DISTINCT, self.bob["key"])
        self.ann_user = self.svc.user_for_token(self.ann_s["token"])
        self.bob_user = self.svc.user_for_token(self.bob_s["token"])
        self.svc.chat(self.ann_user, "hello from Ann")
        self.svc.chat(self.bob_user, "hello from Bob")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def journal(self):
        return (Path(self.root) / "auth.jsonl").read_text(encoding="utf-8")

    # --- disable and enable --------------------------------------------

    def test_a_disabled_user_cannot_log_in_even_with_the_right_key(self):
        self.svc.set_user_disabled("Ann", True)
        with self.assertRaises(ApiError) as err:
            self.svc.login("Ann", self.ann["key"])
        self.assertEqual(err.exception.status, 403)

    def test_a_wrong_key_for_a_disabled_user_gets_the_same_answer_as_for_any_other(self):
        self.svc.set_user_disabled("Ann", True)
        with self.assertRaises(ApiError) as err:
            self.svc.login("Ann", "k_wrong_wrong_wrong_wrong")
        self.assertEqual(err.exception.status, 401)

    def test_disabling_ends_the_live_session_at_once(self):
        self.assertIsNotNone(self.svc.user_for_token(self.ann_s["token"]))
        self.svc.set_user_disabled("Ann", True)
        self.assertIsNone(self.svc.user_for_token(self.ann_s["token"]))

    def test_disabling_from_another_process_ends_the_running_session(self):
        other = make_service(self.root)  # the CLI is a separate process with its own connection
        try:
            other.set_user_disabled("Ann", True)
        finally:
            other.close()
        self.assertIsNone(self.svc.user_for_token(self.ann_s["token"]))

    def test_disable_keeps_the_data(self):
        folder = Path(self.root) / "users" / self.ann_user.id
        before = sorted(p.name for p in folder.iterdir())
        self.svc.set_user_disabled("Ann", True)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), before)

    def test_enable_lets_the_user_log_in_again_and_keeps_their_chats(self):
        chats = self.svc.list_conversations(self.ann_user)
        self.svc.set_user_disabled("Ann", True)
        self.svc.set_user_disabled("Ann", False)
        again = self.svc.login("Ann", self.ann["key"])
        user = self.svc.user_for_token(again["token"])
        self.assertEqual(user.name, "Ann")
        self.assertEqual(self.svc.list_conversations(user), chats)

    def test_disable_and_enable_do_not_touch_other_users(self):
        self.svc.set_user_disabled("Ann", True)
        self.assertIsNotNone(self.svc.user_for_token(self.bob_s["token"]))
        self.svc.login(DISTINCT, self.bob["key"])

    def test_disable_and_enable_are_journaled_without_the_name(self):
        self.svc.set_user_disabled(DISTINCT, True)
        self.svc.set_user_disabled(DISTINCT, False)
        log = self.journal()
        self.assertIn("user_disabled", log)
        self.assertIn("user_enabled", log)
        self.assertNotIn(DISTINCT, log)

    def test_a_disabled_login_attempt_is_journaled_without_the_name(self):
        self.svc.set_user_disabled(DISTINCT, True)
        with self.assertRaises(ApiError):
            self.svc.login(DISTINCT, self.bob["key"])
        self.assertIn("login_disabled", self.journal())
        self.assertNotIn(DISTINCT, self.journal())

    def test_an_unknown_name_is_a_clean_404(self):
        with self.assertRaises(ApiError) as err:
            self.svc.set_user_disabled("Nobody", True)
        self.assertEqual(err.exception.status, 404)

    # --- list ----------------------------------------------------------

    def test_list_shows_names_and_status(self):
        self.svc.set_user_disabled("Ann", True)
        rows = {u["name"]: u["disabled"] for u in self.svc.list_users()}
        self.assertEqual(rows, {"Ann": True, DISTINCT: False})

    # --- delete --------------------------------------------------------

    def test_delete_needs_the_exact_name_typed_back(self):
        folder = Path(self.root) / "users" / self.ann_user.id
        for wrong in ("", "ann", "Ann ", "Bob", None):
            with self.assertRaises(ApiError) as err:
                self.svc.delete_user("Ann", wrong)
            self.assertEqual(err.exception.status, 400)
        self.assertTrue(folder.exists())
        self.assertIsNotNone(self.svc.users.find("Ann"))

    def test_delete_removes_the_account_its_sessions_and_its_folder(self):
        folder = Path(self.root) / "users" / self.ann_user.id
        self.assertTrue(folder.exists())
        done = self.svc.delete_user("Ann", "Ann")
        self.assertTrue(done["deleted"])
        self.assertIsNone(self.svc.users.find("Ann"))
        self.assertIsNone(self.svc.user_for_token(self.ann_s["token"]))
        with self.assertRaises(ApiError):
            self.svc.login("Ann", self.ann["key"])
        self.assertFalse(folder.exists())

    def test_delete_leaves_every_other_user_untouched(self):
        bob_folder = Path(self.root) / "users" / self.bob_user.id
        bob_before = sorted(str(p.relative_to(bob_folder)) for p in bob_folder.rglob("*"))
        bob_chats = self.svc.list_conversations(self.bob_user)
        self.svc.delete_user("Ann", "Ann")
        self.assertEqual(sorted(str(p.relative_to(bob_folder)) for p in bob_folder.rglob("*")), bob_before)
        self.assertIsNotNone(self.svc.user_for_token(self.bob_s["token"]))
        self.assertEqual(self.svc.list_conversations(self.bob_user), bob_chats)
        self.assertIn(DISTINCT, [u["name"] for u in self.svc.list_users()])

    def test_the_users_database_keeps_the_other_rows(self):
        self.svc.delete_user("Ann", "Ann")
        db = sqlite3.connect(str(Path(self.root) / "users.db"))
        try:
            names = [r[0] for r in db.execute("SELECT name FROM users")]
        finally:
            db.close()
        self.assertEqual(names, [DISTINCT])

    def test_delete_is_journaled_with_a_count_and_no_name(self):
        self.svc.delete_user("Ann", "Ann")
        line = [ln for ln in self.journal().splitlines() if "user_deleted" in ln]
        self.assertEqual(len(line), 1)
        self.assertNotIn("Ann", line[0])
        self.assertNotIn(self.ann_user.id, line[0])  # the deleted id is not written with the record
        record = json.loads(line[0])
        self.assertGreater(record["count"], 0)
        self.assertNotIn("name", record)

    def test_a_deleted_user_cannot_bring_their_folder_back(self):
        folder = Path(self.root) / "users" / self.ann_user.id
        self.svc.delete_user("Ann", "Ann")
        with self.assertRaises(UserGone):
            with self.svc.workspaces.locked(self.ann_user.id):
                pass
        self.assertFalse(folder.exists())

    def test_a_chat_that_was_already_running_finishes_before_the_wipe(self):
        started, release = threading.Event(), threading.Event()
        real = self.svc.workspaces.locked

        def slow_locked(user_id):
            return _Holder(real(user_id), started, release)

        with mock.patch.object(self.svc.workspaces, "locked", side_effect=slow_locked):
            t = threading.Thread(target=self.svc.chat, args=(self.ann_user, "still running"))
            t.start()
            started.wait(5)
            deleter = threading.Thread(target=self.svc.delete_user, args=("Ann", "Ann"))
            deleter.start()
            release.set()
            t.join(10)
            deleter.join(10)
        self.assertFalse((Path(self.root) / "users" / self.ann_user.id).exists())

    def test_a_delete_that_cannot_remove_files_says_so_and_journals_it(self):
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            with self.assertRaises(ApiError) as err:
                self.svc.delete_user("Ann", "Ann")
        self.assertEqual(err.exception.status, 500)
        self.assertIn("--finish", err.exception.message)
        self.assertIn("user_delete_incomplete", self.journal())
        # The account is disabled and marked as deleting: nobody can log in, and the row stays.
        self.assertTrue(self.svc.users.is_deleting(self.ann_user.id))
        self.assertIsNone(self.svc.user_for_token(self.ann_s["token"]))
        with self.assertRaises(ApiError):
            self.svc.login("Ann", self.ann["key"])

    def test_a_half_deleted_account_is_listed_as_deleting(self):
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            with self.assertRaises(ApiError):
                self.svc.delete_user("Ann", "Ann")
        row = {u["name"]: u for u in self.svc.list_users()}["Ann"]
        self.assertTrue(row["deleting"])

    def test_plain_delete_refuses_a_half_deleted_account_and_says_to_finish(self):
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            with self.assertRaises(ApiError):
                self.svc.delete_user("Ann", "Ann")
        with self.assertRaises(ApiError) as err:
            self.svc.delete_user("Ann", "Ann")
        self.assertEqual(err.exception.status, 409)

    def test_finish_removes_the_leftover_folder_and_the_account(self):
        folder = Path(self.root) / "users" / self.ann_user.id
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            with self.assertRaises(ApiError):
                self.svc.delete_user("Ann", "Ann")
        self.assertTrue(folder.exists())
        done = self.svc.delete_user("Ann", "Ann", finish=True)
        self.assertTrue(done["deleted"])
        self.assertFalse(folder.exists())
        self.assertIsNone(self.svc.users.find("Ann"))
        self.assertIsNotNone(self.svc.users.find(DISTINCT))

    def test_finish_refuses_an_account_that_was_not_half_deleted(self):
        with self.assertRaises(ApiError) as err:
            self.svc.delete_user("Ann", "Ann", finish=True)
        self.assertEqual(err.exception.status, 409)
        self.assertIsNotNone(self.svc.users.find("Ann"))

    def test_finish_still_needs_the_typed_name(self):
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            with self.assertRaises(ApiError):
                self.svc.delete_user("Ann", "Ann")
        with self.assertRaises(ApiError) as err:
            self.svc.delete_user("Ann", "ann", finish=True)
        self.assertEqual(err.exception.status, 400)
        self.assertIsNotNone(self.svc.users.find("Ann"))

    def test_delete_from_the_cli_asks_for_the_name_and_stops_on_a_mismatch(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.root}), \
                mock.patch("builtins.input", return_value="nope"), redirect_stdout(out):
            code = main(["delete-user", "Ann"])
        self.assertEqual(code, 1)
        self.assertIn("Not deleted", out.getvalue())
        self.assertIsNotNone(make_service(self.root).users.find("Ann"))

    def test_delete_from_the_cli_with_the_right_name_deletes(self):
        self.svc.close()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.root}), \
                mock.patch("builtins.input", return_value="Ann"), redirect_stdout(out):
            code = main(["delete-user", "Ann"])
        self.assertEqual(code, 0)
        self.assertIn("Deleted Ann", out.getvalue())
        self.svc = make_service(self.root)
        self.assertIsNone(self.svc.users.find("Ann"))
        self.assertIsNotNone(self.svc.users.find(DISTINCT))

    def test_finish_from_the_cli_on_an_active_account_says_to_use_plain_delete(self):
        self.svc.close()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.root}), \
                mock.patch("builtins.input", return_value="Ann"), redirect_stdout(out):
            code = main(["delete-user", "Ann", "--finish"])
        self.svc = make_service(self.root)
        self.assertEqual(code, 1)
        self.assertIn("not half-deleted", out.getvalue())
        self.assertIsNotNone(self.svc.users.find("Ann"))

    def test_users_command_lists_status_from_the_cli(self):
        self.svc.set_user_disabled("Ann", True)
        self.svc.close()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.root}), redirect_stdout(out):
            code = main(["users"])
        self.svc = make_service(self.root)
        self.assertEqual(code, 0)
        self.assertIn("Ann  disabled", out.getvalue())
        self.assertIn(f"{DISTINCT}  active", out.getvalue())


class _Holder:
    """Context manager that signals when a chat holds its workspace, and waits before releasing it."""

    def __init__(self, inner, started, release):
        self.inner, self.started, self.release = inner, started, release

    def __enter__(self):
        ws = self.inner.__enter__()
        self.started.set()
        self.release.wait(5)
        return ws

    def __exit__(self, *exc):
        return self.inner.__exit__(*exc)


class UpgradeKeepsDisabled(unittest.TestCase):
    def test_an_old_database_gets_the_disabled_column_and_login_still_works(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "users.db")
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                                    key_hash TEXT NOT NULL, created REAL NOT NULL);
            """)
            import hashlib
            key = "k_old_schema_key_1234567890abcdef"
            db.execute("INSERT INTO users VALUES (?,?,?,?,?)",
                       ("a" * 32, "Old", "old", hashlib.sha256(key.encode()).hexdigest(), 1.0))
            db.commit()
            db.close()
            users = Users(path)
            try:
                cols = {r["name"] for r in users.db.execute("PRAGMA table_info(users)")}
                self.assertIn("disabled", cols)
                self.assertIn("session_gen", cols)
                token, user = users.login("Old", key)
                self.assertEqual(user.name, "Old")
                users.set_disabled(user.id, True)
                self.assertIsNone(users.verify(token))
            finally:
                users.close()


class AdminRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = make_service(cls.tmp.name)
        cls.svc.create_user("Ann")
        cls.svc.create_user("Bea")
        cls.svc.create_user("Cy")
        cls.server = make_server(cls.svc, port=0, admin_key=ADMIN)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, key=ADMIN):
        headers = {"X-Requested-With": "mahiki", "Content-Type": "application/json"}
        headers.update(device_headers(type(self).svc, path, body))
        if key is not None:
            headers["X-Admin-Key"] = key
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, "/api/v1" + path, body=json.dumps(body).encode() if body is not None else None,
                     headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def test_the_list_needs_the_admin_key(self):
        self.assertEqual(self.call("GET", "/admin/users", key=None)[0], 403)
        status, data = self.call("GET", "/admin/users")
        self.assertEqual(status, 200)
        self.assertIn("Ann", [u["name"] for u in data["users"]])

    def test_disable_and_enable_over_the_api(self):
        self.assertEqual(self.call("POST", "/admin/users/disable", {"name": "Cy"})[0], 200)
        self.assertTrue(any(u["name"] == "Cy" and u["disabled"] for u in self.svc.list_users()))
        self.assertEqual(self.call("POST", "/admin/users/enable", {"name": "Cy"})[0], 200)
        self.assertTrue(any(u["name"] == "Cy" and not u["disabled"] for u in self.svc.list_users()))

    def test_disable_needs_the_admin_key(self):
        self.assertEqual(self.call("POST", "/admin/users/disable", {"name": "Ann"}, key=None)[0], 403)

    def test_delete_needs_the_name_typed_back_over_the_api(self):
        self.svc.create_user("Dee")
        self.assertEqual(self.call("POST", "/admin/users/delete", {"name": "Dee"})[0], 400)
        self.assertEqual(self.call("POST", "/admin/users/delete", {"name": "Dee", "confirm": "dee"})[0], 400)
        self.assertIsNotNone(self.svc.users.find("Dee"))
        status, data = self.call("POST", "/admin/users/delete", {"name": "Dee", "confirm": "Dee"})
        self.assertEqual(status, 200)
        self.assertTrue(data["deleted"])
        self.assertIsNone(self.svc.users.find("Dee"))

    def test_finish_over_the_api_finishes_a_half_deleted_account(self):
        eve = self.svc.create_user("Eve")
        self.svc.chat(self.svc.users.find("Eve"), "hello from Eve")  # creates her folder
        self.assertIsNotNone(eve)
        with mock.patch("mahiki.service.shutil.rmtree", side_effect=OSError("file in use")):
            self.assertEqual(self.call("POST", "/admin/users/delete", {"name": "Eve", "confirm": "Eve"})[0], 500)
        self.assertEqual(self.call("POST", "/admin/users/delete", {"name": "Eve", "confirm": "Eve"})[0], 409)
        status, data = self.call("POST", "/admin/users/delete", {"name": "Eve", "confirm": "Eve", "finish": True})
        self.assertEqual(status, 200)
        self.assertIsNone(self.svc.users.find("Eve"))

    def test_an_unknown_name_is_a_404_for_admin_calls(self):
        self.assertEqual(self.call("POST", "/admin/users/disable", {"name": "Nobody"})[0], 404)

    def test_wrong_admin_keys_are_limited_per_address_on_these_routes_too(self):
        for _ in range(5):
            self.call("GET", "/admin/users", key="adm_wrong_key_xxxxxxxxxxxxxx")
        self.assertEqual(self.call("GET", "/admin/users", key="adm_wrong_key_xxxxxxxxxxxxxx")[0], 429)
        self.assertEqual(self.call("GET", "/admin/users")[0], 200)  # the right key still works


if __name__ == "__main__":
    unittest.main()
