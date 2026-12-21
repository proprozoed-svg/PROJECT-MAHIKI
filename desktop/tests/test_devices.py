"""Device keys and step-up approvals: headers, the 401 and 429 messages, and where the user's key goes."""
import io
import json
import tempfile
import unittest
import urllib.error

from PySide6.QtCore import QCoreApplication  # noqa: F401
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QLineEdit

from mahiki_desktop import api as api_module
from mahiki_desktop.api import (action_hash, DEVICE_NOT_PAIRED, LOCKED, SESSION_ENDED, WRONG_KEY_FOR_APPROVAL, Approval, ApiError,
                                HttpApi, is_device_problem)
from tests.test_ui import make_window

app = QApplication.instance() or QApplication([])


def approval(expires_in, approval_id=7):
    return Approval(approval_id, "t1", "fs.delete", 3, "fs.delete {\"path\": \"a.txt\"}", expires_in=expires_in)


class FakeOpener:
    """Stands in for the HTTP opener: records each request and answers with a status and body."""

    def __init__(self, status=200, body=None):
        self.status = status
        self.body = body if body is not None else {}
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        if self.status == 200:
            return _Resp(json.dumps(self.body).encode())
        raise urllib.error.HTTPError(req.full_url, self.status, "x", {},
                                     io.BytesIO(json.dumps({"error": self.body}).encode()))


class _Resp:
    def __init__(self, raw):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self._raw


def client(opener, key="dk_test_device_1"):
    api = HttpApi("http://127.0.0.1:8765", device_key=key)
    api._token = "t_session"  # a signed-in session, so the calls under test are not refused for sign-in
    api_module._OPENER = opener  # the tests replace the opener only; the real one is restored in tearDown
    return api


class DeviceHeaderTests(unittest.TestCase):
    def setUp(self):
        self.real = api_module._OPENER

    def tearDown(self):
        api_module._OPENER = self.real

    def test_the_device_key_goes_on_every_request(self):
        opener = FakeOpener(body={"pending": []})
        api = client(opener)
        api.pending()
        api_module._OPENER = FakeOpener(body={"token": "t_x", "user": {"id": "1", "name": "Asha"}})
        api.login("Asha", "k_key")  # sign-in is a request too, so it carries the device key
        headers = {k.lower(): v for k, v in opener.requests[0].headers.items()}
        self.assertEqual(headers["x-device-key"], "dk_test_device_1")
        self.assertEqual(headers["authorization"], "Bearer t_session")

    def test_no_device_key_means_no_request_is_sent(self):
        opener = FakeOpener()
        api_module._OPENER = opener
        api = HttpApi("http://127.0.0.1:8765")
        with self.assertRaises(ApiError) as ctx:
            api.login("Asha", "k_key")
        self.assertEqual(str(ctx.exception), DEVICE_NOT_PAIRED)
        self.assertEqual(opener.requests, [], "nothing is sent without a device key")

    def test_a_refused_device_at_login_is_shown_not_taken_as_a_wrong_key(self):
        api_module._OPENER = FakeOpener(401, "this device is not registered")
        with self.assertRaises(ApiError) as ctx:
            client(api_module._OPENER).login("Asha", "k_key")
        self.assertEqual(str(ctx.exception), DEVICE_NOT_PAIRED)

    def test_a_wrong_user_key_at_login_is_still_just_false(self):
        api_module._OPENER = FakeOpener(401, "wrong name or key")
        self.assertFalse(client(api_module._OPENER).login("Asha", "k_bad"))

    def test_a_401_with_other_text_means_the_session_ended(self):
        api_module._OPENER = FakeOpener(401, "log in first")
        with self.assertRaises(ApiError) as ctx:
            client(api_module._OPENER).facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)


class DeviceLimitMessageTests(unittest.TestCase):
    def setUp(self):
        self.real = api_module._OPENER

    def tearDown(self):
        api_module._OPENER = self.real

    def test_the_429_names_the_active_devices(self):
        text = "3 devices are already in use (PC 1, PC 2, PC 3); wait for one to go idle, or revoke one"
        api_module._OPENER = FakeOpener(429, text)
        with self.assertRaises(ApiError) as ctx:
            client(api_module._OPENER).login("Asha", "k_key")
        message = str(ctx.exception)
        self.assertEqual(ctx.exception.status, 429)
        self.assertTrue(is_device_problem(message))
        self.assertTrue(message.startswith("Too many devices."))
        self.assertIn("PC 1, PC 2, PC 3", message)

    def test_a_lockout_429_is_still_the_lockout_message(self):
        api_module._OPENER = FakeOpener(429, "too many attempts; wait and try again")
        with self.assertRaises(ApiError) as ctx:
            client(api_module._OPENER).login("Asha", "k_key")
        self.assertEqual(str(ctx.exception), LOCKED)
        self.assertFalse(is_device_problem(str(ctx.exception)))


class StepUpTests(unittest.TestCase):
    def setUp(self):
        self.real = api_module._OPENER

    def tearDown(self):
        api_module._OPENER = self.real

    def test_approve_sends_the_user_key_once_and_deny_sends_none(self):
        opener = FakeOpener(body={"ok": True})
        api_module._OPENER = opener
        api = client(opener)
        api.decide(7, True, "k_user_key", action_hash("fs.delete a.txt"))
        api.decide(8, False)
        approve_body = json.loads(opener.requests[0].data)
        deny_body = json.loads(opener.requests[1].data)
        self.assertEqual(approve_body, {"decision": "approve", "key": "k_user_key",
                                        "action_hash": action_hash("fs.delete a.txt")})
        self.assertEqual(deny_body, {"decision": "deny"})
        self.assertIn("/approvals/7", opener.requests[0].full_url)

    def test_a_wrong_key_on_approve_approves_nothing(self):
        api_module._OPENER = FakeOpener(403, "approving an action needs your key again")
        with self.assertRaises(ApiError) as ctx:
            client(api_module._OPENER).decide(7, True, "k_wrong", action_hash("fs.delete a.txt"))
        self.assertEqual(str(ctx.exception), WRONG_KEY_FOR_APPROVAL)

    def test_a_task_approval_sends_the_key_the_same_way(self):
        opener = FakeOpener(body={"ok": True})
        api_module._OPENER = opener
        client(opener).decide_task("t1", True, "k_user_key", action_hash("fs.delete ~/x"))
        self.assertEqual(json.loads(opener.requests[0].data),
                         {"decision": "approve", "key": "k_user_key", "action_hash": action_hash("fs.delete ~/x")})
        self.assertIn("/tasks/t1/decide", opener.requests[0].full_url)

    def test_the_mock_refuses_an_approval_with_no_key(self):
        from mahiki_desktop.api import MockApi
        mock = MockApi()
        mock.chat("please write the todo file", "")
        [req] = mock.pending()
        self.assertFalse(mock.decide(req.id, True))
        self.assertFalse(mock.decide(req.id, True, "k_user_key", "not-the-hash"), "a changed action is refused")
        self.assertTrue(mock.decide(req.id, True, "k_user_key", action_hash(req.action)))


class WindowKeyTests(unittest.TestCase):
    def test_approve_asks_for_the_key_and_sends_it_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            shown = approval(300, 7)
            win.approvals.show_pending([shown])  # the card is on screen
            win.api.pending = lambda: [shown]  # and the server still means the same action
            sent = []
            win.api.decide = lambda approval_id, approve, key="", shown_hash="": sent.append((approval_id, approve, key)) or True
            asked = []
            win.key_prompt = lambda: asked.append(1) or "k_user_key"
            win._decide(7, True)
            self.assertEqual(asked, [1])
            self.assertEqual(sent, [(7, True, "k_user_key")])
            self.assertFalse(any(isinstance(v, str) and v == "k_user_key" for v in vars(win).values()),
                             "the key is not kept on the window")

    def test_cancelling_the_key_prompt_approves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win.approvals.show_pending([approval(300, 7)])
            sent = []
            win.api.decide = lambda approval_id, approve, key="", shown_hash="": sent.append(key) or True
            win.key_prompt = lambda: ""
            win._decide(7, True)
            self.assertEqual(sent, [])
            self.assertIn("Nothing approved", win.statusBar().currentMessage())

    def test_deny_asks_for_no_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            asked = []
            sent = []
            win.key_prompt = lambda: asked.append(1) or ""
            win.api.decide = lambda approval_id, approve, key="", shown_hash="": sent.append((approve, key)) or True
            win._decide(7, False)
            self.assertEqual(asked, [])
            self.assertEqual(sent, [(False, "")])

    def test_a_task_approval_asks_for_the_key_too(self):
        from mahiki_desktop.api import Task
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            waiting = Task("t1", "tidy", "needs_approval", False, ("fs.delete",), "fs.delete ~/x")
            win.tasks_view.show_tasks([waiting])
            win.tasks_view.expect("t1")
            win.tasks_view.show_task(waiting)
            win.api.get_task = lambda task_id: waiting
            sent = []
            win.api.decide_task = lambda task_id, approve, key="", shown_hash="": sent.append((task_id, key)) or True
            win.key_prompt = lambda: "k_user_key"
            win._decide_task("t1", True)
            self.assertEqual(sent, [("t1", "k_user_key")])

    def test_sign_in_needs_the_device_key_on_a_real_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp)
            win.mock = False  # the real server path: a device key is required
            win._signed_in("Asha", "k_user_key")
            self.assertEqual(win.sign_in.error.text(), DEVICE_NOT_PAIRED)

    def test_the_device_key_field_is_hidden_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp)
            self.assertEqual(win.sign_in.device.echoMode(), QLineEdit.EchoMode.Password)
            self.assertEqual(win.sign_in.device.accessibleName(), "Device key for this computer")

    def test_a_device_limit_on_polling_is_shown_on_the_notice_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._approvals_failed("Too many devices. 3 devices are already in use (PC 1, PC 2, PC 3); wait.")
            self.assertIn("Too many devices", win.notice.message.text())
            self.assertIn("PC 1", win.notice.message.text())


if __name__ == "__main__":
    unittest.main()
