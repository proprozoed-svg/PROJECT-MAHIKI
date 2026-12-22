"""Login limits, lockout, session expiry, logout, admin key reset, and the append-only journal.

Pipeline tests with a fake clock and a scripted model. No real model, no network.
"""
import tempfile
import unittest
from tests.conv_helper import chat_in_conversation
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.journal import Journal, verify
from mahiki.service import ApiError, Service
from mahiki.users import IDLE_TTL_S, LOCK_S, MAX_FAILS, TOKEN_TTL_S, Users
from tests.support import good_responder
from tests.support import device_headers
from tests.support import decide


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class LoginLimits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder), clock=self.clock)
        self.made = self.svc.create_user("Asha")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def wrong(self, name="Asha", key="k_wrong"):
        with self.assertRaises(ApiError) as err:
            self.svc.login(name, key)
        return err.exception.status

    def test_wrong_logins_end_in_a_lockout_with_429(self):
        statuses = [self.wrong() for _ in range(MAX_FAILS)]
        self.assertEqual(statuses, [401] * MAX_FAILS)
        self.assertEqual(self.wrong(), 429)

    def test_lockout_refuses_wrong_keys_but_not_the_right_key(self):
        # Changed in PR #14 review: a lock only refuses guesses, so the owner's correct key always gets in.
        for _ in range(MAX_FAILS):
            self.wrong()
        self.assertEqual(self.wrong(), 429)
        self.assertEqual(self.svc.login("Asha", self.made["key"])["user"]["name"], "Asha")

    def test_lockout_lifts_after_fifteen_minutes(self):
        for _ in range(MAX_FAILS):
            self.wrong()
        self.clock.advance(LOCK_S + 1)
        self.assertIn("token", self.svc.login("Asha", self.made["key"]))

    def test_failures_older_than_the_window_do_not_count(self):
        for _ in range(MAX_FAILS - 1):
            self.wrong()
        self.clock.advance(601)
        self.assertEqual(self.wrong(), 401)  # a fresh window, not a lockout

    def test_a_good_login_clears_the_count(self):
        for _ in range(MAX_FAILS - 1):
            self.wrong()
        self.svc.login("Asha", self.made["key"])
        self.assertEqual([self.wrong() for _ in range(MAX_FAILS - 1)], [401] * (MAX_FAILS - 1))

    def test_lock_applies_to_unknown_names_too_so_names_are_not_revealed(self):
        for _ in range(MAX_FAILS):
            self.wrong(name="Nobody")
        self.assertEqual(self.wrong(name="Nobody"), 429)
        self.assertEqual(self.wrong(name="Asha"), 401)  # Asha's own count is separate

    def test_locked_attempts_are_journaled_without_the_name(self):
        for _ in range(MAX_FAILS + 1):
            self.wrong(name="Secret Name")
        text = (Path(self.tmp.name) / "auth.jsonl").read_text(encoding="utf-8")
        self.assertIn("login_locked", text)
        self.assertNotIn("Secret Name", text)
        self.assertNotIn("k_wrong", text)


class SessionExpiry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.users = Users(Path(self.tmp.name) / "u.db", clock=self.clock)
        self.user, self.key = self.users.create("Asha")

    def tearDown(self):
        self.users.close()
        self.tmp.cleanup()

    def test_idle_session_ends_after_thirty_minutes(self):
        token, _ = self.users.login("Asha", self.key)
        self.clock.advance(IDLE_TTL_S + 1)
        self.assertIsNone(self.users.verify(token))

    def test_activity_keeps_a_session_alive(self):
        token, _ = self.users.login("Asha", self.key)
        for _ in range(10):
            self.clock.advance(IDLE_TTL_S - 60)
            self.assertIsNotNone(self.users.verify(token))

    def test_absolute_cap_ends_even_an_active_session(self):
        token, _ = self.users.login("Asha", self.key)
        step = IDLE_TTL_S - 60
        while self.clock.t - 1_000_000.0 + step < TOKEN_TTL_S:  # keep it alive right up to the cap
            self.clock.advance(step)
            self.assertIsNotNone(self.users.verify(token))
        self.clock.advance(step)  # still active every step, but now past the 12-hour cap
        self.assertIsNone(self.users.verify(token))

    def test_logout_ends_the_session_now(self):
        token, _ = self.users.login("Asha", self.key)
        self.users.logout(token)
        self.assertIsNone(self.users.verify(token))


class LogoutAndReset(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.made = self.svc.create_user("Asha")
        self.old_key = self.made["key"]
        self.token = self.svc.login("Asha", self.old_key)["token"]
        self.uid = self.made["user"]["id"]

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_logout_ends_the_token(self):
        self.svc.logout(self.token)
        self.assertIsNone(self.svc.user_for_token(self.token))
        with self.assertRaises(ApiError):
            self.svc.logout(self.token)  # already ended

    def test_reset_gives_a_new_key_and_ends_old_sessions(self):
        result = self.svc.reset_key("Asha")
        self.assertNotEqual(result["key"], self.old_key)
        self.assertIsNone(self.svc.user_for_token(self.token))
        with self.assertRaises(ApiError) as err:
            self.svc.login("Asha", self.old_key)
        self.assertEqual(err.exception.status, 401)
        self.assertIn("token", self.svc.login("Asha", result["key"]))

    def test_reset_clears_a_lockout(self):
        for _ in range(MAX_FAILS):
            with self.assertRaises(ApiError):
                self.svc.login("Asha", "k_wrong")
        self.svc.reset_key("Asha")
        self.assertIn("token", self.svc.login("Asha", self.svc.reset_key("Asha")["key"]))

    def test_reset_unknown_name_is_404(self):
        with self.assertRaises(ApiError) as err:
            self.svc.reset_key("Nobody")
        self.assertEqual(err.exception.status, 404)

    def test_reset_journals_the_event_with_no_key_in_it(self):
        new = self.svc.reset_key("Asha")["key"]
        text = (Path(self.tmp.name) / "auth.jsonl").read_text(encoding="utf-8")
        self.assertIn("key_reset", text)
        self.assertNotIn(new, text)
        self.assertNotIn(self.old_key, text)

    def test_reset_clears_pending_approvals_of_that_user(self):
        ws = self.svc.workspaces.for_user(self.uid)
        ws.approvals.approver("t1", "fs.delete", {"path": "x.txt"})
        self.assertEqual(len(self.svc.approvals(self.svc.users.get(self.uid))), 1)
        self.svc.reset_key("Asha")
        self.assertEqual(ws.approvals.pending(), [])


class Journaling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svc = Service(self.root, ScriptedModel(good_responder))
        self.user = self.svc.users.get(self.svc.create_user("Asha")["user"]["id"])

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def journal(self, user=None):
        return (self.root / "users" / (user or self.user).id / "journal.jsonl")

    def test_chat_is_recorded_with_who_what_and_why_but_no_message_text(self):
        secret = "my private gate code is 9911"
        reply = self.svc.chat(self.user, secret)
        text = self.journal().read_text(encoding="utf-8")
        self.assertIn('"event": "chat"', text)
        self.assertIn(reply["task_id"], text)
        self.assertNotIn("9911", text)
        self.assertNotIn("private", text)

    def test_tier3_request_decision_and_use_carry_the_approval_id(self):
        ws = self.svc.workspaces.for_user(self.user.id)
        (ws.gateway.sandbox / "old.txt").write_text("x", encoding="utf-8")
        chat_in_conversation(self.svc, self.user, "delete old.txt")
        req = self.svc.approvals(self.user)[0]["id"]
        decide(self.svc, self.user, req, True)
        chat_in_conversation(self.svc, self.user, "delete old.txt")
        lines = self.journal().read_text(encoding="utf-8").splitlines()
        self.assertTrue(any('"event": "approval_requested"' in ln and f'"approval_id": {req}' in ln for ln in lines))
        self.assertTrue(any('"event": "approval_decided"' in ln and '"decision": "approve"' in ln for ln in lines))
        self.assertTrue(any('"event": "approval_used"' in ln and f'"approval_id": {req}' in ln for ln in lines))

    def test_another_users_journal_never_has_my_events(self):
        other = self.svc.users.get(self.svc.create_user("Ben")["user"]["id"])
        self.svc.chat(self.user, "hello there")
        self.assertNotIn(self.user.id, self.journal(other).read_text(encoding="utf-8") if self.journal(other).exists() else "")
        self.assertIn(self.user.id, self.journal().read_text(encoding="utf-8"))

    def test_journal_has_no_field_for_content_so_content_cannot_leak(self):
        j = Journal(self.root / "scratch.jsonl")
        record = j.append("u1", "chat", message="top secret", rules="also secret", key="k_abc", note="x")
        self.assertNotIn("message", record)
        self.assertNotIn("rules", record)
        self.assertNotIn("key", record)
        self.assertNotIn("top secret", (self.root / "scratch.jsonl").read_text(encoding="utf-8"))

    def test_text_fields_are_cut_to_eighty_characters(self):
        j = Journal(self.root / "cut.jsonl")
        record = j.append("u1", "chat", reason="x" * 500)
        self.assertEqual(len(record["reason"]), 80)


class JournalChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "j.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_intact_chain_verifies(self):
        j = Journal(self.path)
        for i in range(5):
            j.append("u", "chat", count=i)
        self.assertEqual(verify(self.path), (True, 5))

    def test_reopening_continues_the_chain(self):
        Journal(self.path).append("u", "chat")
        j2 = Journal(self.path)
        j2.append("u", "chat")
        self.assertEqual(verify(self.path), (True, 2))

    def test_editing_a_line_is_detected(self):
        j = Journal(self.path)
        for _ in range(3):
            j.append("u", "chat", state="done")
        text = self.path.read_text(encoding="utf-8").replace('"state": "done"', '"state": "fine"', 1)
        self.path.write_text(text, encoding="utf-8")
        ok, _ = verify(self.path)
        self.assertFalse(ok)

    def test_deleting_a_line_is_detected(self):
        j = Journal(self.path)
        for _ in range(3):
            j.append("u", "chat")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
        self.assertFalse(verify(self.path)[0])

    def test_append_never_changes_earlier_bytes(self):
        j = Journal(self.path)
        j.append("u", "chat")
        before = self.path.read_bytes()
        j.append("u", "chat", reason="later")
        self.assertEqual(self.path.read_bytes()[: len(before)], before)


class HttpHardening(unittest.TestCase):
    def test_locked_login_over_http_is_429_and_logout_works(self):
        import http.client
        import json
        import threading

        tmp = tempfile.TemporaryDirectory()
        svc = Service(tmp.name, ScriptedModel(good_responder))
        svc.create_user("Asha")
        server = make_server(svc, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]

        def call(method, path, body=None, token=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            headers = {"X-Requested-With": "mahiki", "Content-Type": "application/json"}
            headers.update(device_headers(svc, path, body, token))
            if token:
                headers["Authorization"] = "Bearer " + token
            conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read() or b"null")
            conn.close()
            return resp.status, data

        try:
            for _ in range(MAX_FAILS):
                call("POST", "/api/v1/login", {"name": "Asha", "key": "k_bad"})
            self.assertEqual(call("POST", "/api/v1/login", {"name": "Asha", "key": "k_bad"})[0], 429)
            key = svc.reset_key("Asha")["key"]
            status, body = call("POST", "/api/v1/login", {"name": "Asha", "key": key})
            self.assertEqual(status, 200)
            self.assertEqual(call("POST", "/api/v1/logout", token=body["token"])[0], 200)
            self.assertEqual(call("GET", "/api/v1/me", token=body["token"])[0], 401)
        finally:
            server.shutdown()
            server.server_close()
            svc.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
