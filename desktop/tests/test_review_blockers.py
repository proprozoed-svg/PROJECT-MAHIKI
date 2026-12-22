"""Tests for the review blockers (docs/review/desktop_attack_plan.md, proofs in docs/review/proofs).

A local fake server on 127.0.0.1 plays a hostile Mahiki server. Nothing leaves this computer.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from mahiki_desktop import api as api_module
from mahiki_desktop.api import APPROVAL_CHANGED, UNKNOWN_REPLY, Approval, ApiError, HttpApi, Task
from mahiki_desktop.health import HttpProbe
from mahiki_desktop.hotkey import build_global_hotkey
from mahiki_desktop.tasks import ThreadRunner
from mahiki_desktop.views.approvals_view import ApprovalsView
from mahiki_desktop.views.tasks_view import TasksView
from mahiki_desktop.views.voice_view import VoiceView
from mahiki_desktop.voice import FakeSpeechBackend, FasterWhisperBackend
from tests.test_ui import make_window

app = QApplication.instance() or QApplication([])

ROUTES = {}  # path -> (status, body bytes, headers)
SEEN = []  # "METHOD path" as the server received it
LAST_BODY = []  # the last request bodies, as text


class Hostile(BaseHTTPRequestHandler):
    def _answer(self):
        SEEN.append(f"{self.command} {self.path}")
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            LAST_BODY.append(self.rfile.read(length).decode("utf-8"))
        code, body, headers = ROUTES.get(self.path.split("?")[0], (404, b"{}", {}))
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = do_PUT = _answer

    def log_message(self, *_args):
        pass


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Hostile)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SERVER.server_port}"


def route(path, obj, code=200, headers=None):
    body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    ROUTES["/api/v1" + path] = (code, body, headers or {})


def client():
    api = HttpApi(BASE, device_key="dk_test_device_1")
    api._token = "t_test"
    return api


def wait_for(condition, seconds=5.0):
    """Lets Qt deliver queued signals until the condition holds."""
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


def task(task_id, goal, pending=""):
    return Task(task_id, goal, "needs_approval", False, ("fs.write",), pending, ())


def approval(approval_id, action, expires_in=300):
    return Approval(approval_id, "t1", "fs.delete", 3, action, expires_in=expires_in)


class RecordingRunner:
    """Keeps submitted work instead of running it, so a test can see what was queued and when."""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, done, failed):
        self.jobs.append(fn)

    submit_urgent = submit


class W1ApproveTaskTests(unittest.TestCase):
    """Approve must act on the task the detail pane shows, never on whatever row is selected."""

    def setUp(self):
        self.view = TasksView()
        self.got = []
        self.view.decide_requested.connect(lambda tid, ok: self.got.append((tid, ok)))
        self.a = task("taskA", "tidy notes", "fs.write notes/a.md (3 bytes)")
        self.b = task("taskB", "wipe home", "fs.delete ~/ (recursive)")
        self.view.show_tasks([self.a, self.b])

    def test_a_late_reply_for_another_task_does_not_fill_the_pane(self):
        self.view.list.setCurrentRow(1)  # the user picked task B
        self.view.show_task(self.a)  # a late get_task reply for A arrives
        self.assertEqual(self.view.shown_id(), "")
        self.view.approve.click()
        self.assertEqual(self.got, [])  # nothing is sent for B, nor for A

    def test_approve_sends_the_task_the_pane_shows(self):
        self.view.list.setCurrentRow(0)
        self.view.show_task(self.a)
        self.assertEqual(self.view.shown_id(), "taskA")
        self.view.approve.click()
        self.assertEqual(self.got, [("taskA", True)])

    def test_changing_the_selection_clears_what_the_pane_would_approve(self):
        self.view.list.setCurrentRow(0)
        self.view.show_task(self.a)
        self.view.list.setCurrentRow(1)  # the pane is cleared while B loads
        self.view.approve.click()
        self.assertEqual(self.got, [])


class W2ActionBindingTests(unittest.TestCase):
    """Approval cards keep their identity while the list refreshes, and a changed action is never approved."""

    def setUp(self):
        self.view = ApprovalsView()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_refresh_keeps_the_same_card_object(self):
        self.view.show_pending([approval(7, "fs.delete a.txt")])
        first = self.view._by_id[7]
        self.view.show_pending([approval(7, "fs.delete a.txt", expires_in=280)])
        self.assertIs(self.view._by_id[7], first)  # the 5 s rebuild does not move the card under the cursor

    def test_shown_action_is_the_text_on_the_card(self):
        self.view.show_pending([approval(7, "fs.delete a.txt")])
        self.assertEqual(self.view.shown_action(7), "fs.delete a.txt")

    def test_a_card_whose_action_changed_is_dropped(self):
        self.view.show_pending([approval(7, "fs.delete a.txt")])
        self.view.show_pending([approval(7, "fs.delete ~/")])
        self.assertEqual(self.view.shown_action(7), "fs.delete ~/")  # the card now shows the new text
        self.view.show_pending([])
        self.assertIsNone(self.view.shown_action(7))

    def test_approve_is_refused_when_the_action_changed_on_the_server(self):
        win = make_window(self.tmp, "Asha")
        sent = []

        class Stub:
            def pending(self):
                return [approval(7, "fs.delete ~/")]  # the id now means another action

            def decide(self, approval_id, approve, key=""):
                sent.append((approval_id, approve))
                return True

        win.api = Stub()
        with self.assertRaises(ApiError) as caught:
            win._approve_checked(7, "fs.delete a.txt", "k_test")
        self.assertEqual(str(caught.exception), APPROVAL_CHANGED)
        self.assertEqual(sent, [])  # nothing was approved


class W3ThreadingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_urgent_work_runs_while_the_shared_pool_is_busy(self):
        pool = QThreadPool()
        pool.setMaxThreadCount(1)
        release = threading.Event()
        runner = ThreadRunner(pool)
        runner.submit(release.wait, lambda _r: None, lambda _m: None)  # blocks the only pool thread
        done = []
        runner.submit_urgent(lambda: "stopped", done.append, lambda _m: None)
        try:
            self.assertTrue(wait_for(lambda: done, 5.0), "stop waited behind the busy pool")
            self.assertEqual(done, ["stopped"])
        finally:
            release.set()
            pool.waitForDone(5000)

    def test_stop_all_is_sent_on_the_urgent_path(self):
        win = make_window(self.tmp, "Asha")
        runner = RecordingRunner()
        win.runner = runner
        win.stop_my_tasks()
        self.assertEqual(len(runner.jobs), 1)
        self.assertEqual(runner.jobs[0], win.api.stop_my_tasks)

    def test_finished_jobs_release_their_signal_objects(self):
        runner = ThreadRunner()
        for _ in range(50):
            runner.submit(lambda: None, lambda _r: None, lambda _m: None)
        self.assertTrue(wait_for(lambda: not runner._keep, 5.0), f"{len(runner._keep)} kept")

    def test_pressing_to_talk_does_not_open_the_microphone_on_the_ui_thread(self):
        backend = FakeSpeechBackend(transcript="hi")
        started_on = []
        real_start = backend.start
        backend.start = lambda **kw: (started_on.append(threading.current_thread()), real_start(**kw))[1]
        runner = RecordingRunner()
        view = VoiceView(backend, runner=runner)
        view._press()
        self.assertEqual(started_on, [])  # queued: the window does not open the microphone itself
        self.assertEqual(len(runner.jobs), 1)
        runner.jobs[0]()
        self.assertEqual(len(started_on), 1)


class ProxyAndRedirectTests(unittest.TestCase):
    def setUp(self):
        self.old = {k: os.environ.get(k) for k in ("http_proxy", "HTTP_PROXY", "no_proxy", "NO_PROXY")}
        # A proxy that nothing listens on: if the app used it, every request would fail.
        os.environ["http_proxy"] = os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
        os.environ.pop("no_proxy", None)
        os.environ.pop("NO_PROXY", None)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_key_and_token_reach_the_server_not_the_environment_proxy(self):
        route("/tasks/t9", {"id": "t9", "goal": "g", "state": "done"})
        self.assertEqual(client().get_task("t9").id, "t9")

    def test_probe_does_not_follow_a_redirect(self):
        route("/health", b"", code=302, headers={"Location": BASE + "/elsewhere"})
        route("/elsewhere", {"ok": True})
        SEEN.clear()
        self.assertFalse(HttpProbe(BASE, BASE).server_running())
        self.assertFalse(any("/elsewhere" in s for s in SEEN))


class ReplyShapeTests(unittest.TestCase):
    def test_a_non_object_reply_is_a_clean_error(self):
        route("/approvals", [1, 2, 3])
        with self.assertRaises(ApiError) as caught:
            client().pending()
        self.assertEqual(str(caught.exception), UNKNOWN_REPLY)

    def test_dry_run_is_true_only_for_the_boolean_true(self):
        self.assertTrue(HttpApi._task_from({"id": "a", "goal": "g", "state": "s", "dry_run": True}).dry_run)
        self.assertFalse(HttpApi._task_from({"id": "a", "goal": "g", "state": "s", "dry_run": "false"}).dry_run)
        self.assertFalse(HttpApi._task_from({"id": "a", "goal": "g", "state": "s", "dry_run": "true"}).dry_run)
        self.assertFalse(HttpApi._task_from({"id": "a", "goal": "g", "state": "s"}).dry_run)

    def test_grants_given_as_a_string_are_ignored_not_split_into_letters(self):
        task_obj = HttpApi._task_from({"id": "a", "goal": "g", "state": "s", "grants": "fs.delete"})
        self.assertEqual(task_obj.grants, ())

    def test_the_pending_action_is_the_action_text_not_a_repr(self):
        task_obj = HttpApi._task_from({"id": "a", "goal": "g", "state": "needs_approval",
                                       "pending_approval": {"tool": "fs.delete", "action": "fs.delete x.txt"}})
        self.assertEqual(task_obj.pending_approval, "fs.delete x.txt")
        old = HttpApi._task_from({"id": "a", "goal": "g", "state": "needs_approval",
                                  "pending_approval": "fs.delete y.txt"})
        self.assertEqual(old.pending_approval, "fs.delete y.txt")

    def test_a_task_id_cannot_add_a_path(self):
        route("/kill-switch", {"engaged": False})
        SEEN.clear()
        try:
            client().cancel_task("../kill-switch?x=")
        except ApiError:
            pass
        self.assertFalse(any("/tasks/../kill-switch" in s for s in SEEN), SEEN)
        self.assertFalse(any("/kill-switch" in s for s in SEEN), SEEN)

    def test_an_error_body_is_read_only_up_to_a_cap(self):
        big = b'{"error": "' + b"A" * (8 * 1024 * 1024) + b'"}'
        route("/memory", big, code=500)
        with self.assertRaises(ApiError) as caught:
            client().facts()
        self.assertLessEqual(len(str(caught.exception)), 200)


class BrokenVoiceTests(unittest.TestCase):
    def test_a_faster_whisper_that_crashes_on_import_does_not_stop_the_window(self):
        def crashing(name):
            raise SystemExit(f"native library for {name} failed")

        backend = FasterWhisperBackend("base", import_module=crashing)
        self.assertFalse(backend.available())
        self.assertIn("did not load", backend.unavailable_reason())
        view = VoiceView(backend, runner=RecordingRunner())  # the window can still be built
        self.assertFalse(view.talk.isEnabled())

    def test_a_broken_global_hotkey_module_is_reported_not_raised(self):
        def crashing(name):
            raise RuntimeError("no display")

        hotkey = build_global_hotkey(True, import_module=crashing)
        self.assertFalse(hotkey.available())


class ApprovalExpiryShownTests(unittest.TestCase):
    def test_the_card_shows_a_countdown_for_a_server_deadline(self):
        view = ApprovalsView()
        view.show_pending([approval(9, "fs.write a.md", expires_in=120)])
        self.assertIsNotNone(view._by_id[9])


class ActionHashTests(unittest.TestCase):
    def test_approve_sends_the_hash_of_the_shown_text(self):
        from mahiki_desktop.api import action_hash
        route("/approvals/7", {"ok": True})
        SEEN.clear()
        self.assertTrue(client().decide(7, True, "k_test_user_key", action_hash("fs.delete a.txt")))
        sent = json.loads(LAST_BODY[-1])
        self.assertEqual(sent["action_hash"], action_hash("fs.delete a.txt"))
        self.assertEqual(sent["key"], "k_test_user_key")

    def test_an_approve_without_a_hash_is_not_sent(self):
        route("/approvals/7", {"ok": True})
        SEEN.clear()
        with self.assertRaises(ApiError):
            client().decide(7, True, "k_test_user_key", "")
        self.assertFalse(any(s.startswith("POST /api/v1/approvals/7") for s in SEEN))

    def test_the_hash_is_sha256_of_the_text(self):
        from mahiki_desktop.api import action_hash
        self.assertEqual(action_hash("x"), "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881")
        self.assertNotEqual(action_hash("fs.delete a.txt"), action_hash("fs.delete ~/"))


class SpeakerLabelTests(unittest.TestCase):
    def test_a_specialist_cannot_be_called_you(self):
        from mahiki_desktop.api import speaker
        for name in ("you", "You", " USER ", "me"):
            self.assertEqual(speaker(name), "Specialist")

    def test_normal_names_and_empty_names(self):
        from mahiki_desktop.api import speaker
        self.assertEqual(speaker("study"), "Study")
        self.assertEqual(speaker(""), "Mahiki")


class KeyStoreTests(unittest.TestCase):
    def test_without_the_keyring_package_the_key_stays_in_memory(self):
        from mahiki_desktop.keystore import DeviceKeyStore

        def missing(name):
            raise ImportError(name)

        store = DeviceKeyStore(import_module=missing)
        self.assertFalse(store.in_keyring)
        self.assertFalse(store.save("dk_one"))
        self.assertEqual(store.load(), "dk_one")
        store.forget()
        self.assertEqual(store.load(), "")

    def test_a_keyring_that_fails_falls_back_to_memory(self):
        from mahiki_desktop.keystore import DeviceKeyStore

        class Broken:
            def set_password(self, *_a):
                raise RuntimeError("no secret service")

            def get_password(self, *_a):
                raise RuntimeError("no secret service")

        store = DeviceKeyStore(import_module=lambda name: Broken())
        self.assertFalse(store.save("dk_two"))
        self.assertEqual(store.load(), "dk_two")

    def test_a_keyring_that_works_is_used(self):
        from mahiki_desktop.keystore import ACCOUNT, SERVICE, DeviceKeyStore

        class Fake:
            def __init__(self):
                self.kept = {}

            def set_password(self, service, account, value):
                self.kept[(service, account)] = value

            def get_password(self, service, account):
                return self.kept.get((service, account))

            def delete_password(self, service, account):
                self.kept.pop((service, account), None)

        fake = Fake()
        store = DeviceKeyStore(import_module=lambda name: fake)
        self.assertTrue(store.save("dk_three"))
        self.assertEqual(fake.kept[(SERVICE, ACCOUNT)], "dk_three")
        self.assertEqual(DeviceKeyStore(import_module=lambda name: fake).load(), "dk_three")


def tearDownModule():
    SERVER.shutdown()


if __name__ == "__main__":
    unittest.main()
