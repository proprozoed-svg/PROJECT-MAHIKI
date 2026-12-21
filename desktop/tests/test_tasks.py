"""Tasks and the kill switch: the documented rules, on the stub server and in the window (offscreen)."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import ApiError, HttpApi, KillSwitch, MockApi  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.tasks_view import dry_run_banner, parse_grants, parse_steps  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class ParseTests(unittest.TestCase):
    def test_steps_and_json_args(self):
        steps, error = parse_steps('fs.read\nfs.write {"path": "a.txt"}')
        self.assertEqual(error, "")
        self.assertEqual(steps, [{"tool": "fs.read", "args": {}}, {"tool": "fs.write", "args": {"path": "a.txt"}}])

    def test_bad_json_names_the_line(self):
        steps, error = parse_steps("fs.read\nfs.write {bad")
        self.assertEqual(steps, [])
        self.assertIn("Line 2", error)

    def test_args_must_be_an_object(self):
        _, error = parse_steps('fs.write ["a"]')
        self.assertIn("object", error)

    def test_no_steps_is_an_error(self):
        self.assertIn("at least one step", parse_steps("   \n  ")[1])

    def test_grants_split_on_commas_and_semicolons(self):
        self.assertEqual(parse_grants("fs.read, fs.write;"), ["fs.read", "fs.write"])

    def test_dry_run_banner_says_nothing_runs(self):
        self.assertIn("nothing runs", dry_run_banner(True))
        self.assertIn("LIVE", dry_run_banner(False))


class MockTaskRuleTests(unittest.TestCase):
    def test_dry_run_logs_and_calls_nothing(self):
        api = MockApi()
        task = api.create_task("check notes", [{"tool": "fs.read", "args": {}}], ["fs.read"], True)
        self.assertTrue(task.dry_run)
        self.assertIn("would_run", [line.event for line in task.log])

    def test_a_step_outside_the_grants_is_refused(self):
        with self.assertRaises(ApiError):
            MockApi().create_task("x", [{"tool": "fs.write", "args": {}}], ["fs.read"], True)

    def test_stop_my_tasks_stops_active_tasks_and_global_switch_blocks_new_ones(self):
        api = MockApi()
        # a live delete waits for approval, so the task is still active when the stop comes
        task = api.create_task("tidy up", [{"tool": "fs.delete", "args": {"path": "old.txt"}}],
                               ["fs.delete"], False)
        self.assertEqual(task.state, "needs_approval")
        self.assertEqual(api.stop_my_tasks(), 1)
        self.assertEqual(api.get_task(task.id).state, "cancelled")
        api._kill = KillSwitch(True, "now", "admin")  # the server's global switch, set by the admin only
        with self.assertRaises(ApiError) as ctx:
            api.create_task("new", [{"tool": "fs.read", "args": {}}], ["fs.read"], True)
        self.assertEqual(ctx.exception.status, 409)


class _Stub(BaseHTTPRequestHandler):
    """Speaks the documented task and kill-switch routes."""
    kill = False
    tasks = {}
    seen = []

    def log_message(self, *a):
        return

    def _json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _authed(self):
        return self.headers.get("Authorization") == "Bearer t_ok"

    def do_GET(self):
        _Stub.seen.append(("GET", self.path, None))
        if not self._authed():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/kill-switch":
            return self._json({"engaged": _Stub.kill, "changed": "t", "by": "you"})
        if self.path == "/api/v1/tasks":
            return self._json({"tasks": [{"id": k, "goal": v["goal"], "state": v["state"], "dry_run": v["dry_run"],
                                          "grants": v["grants"]} for k, v in _Stub.tasks.items()]})
        if self.path.startswith("/api/v1/tasks/"):
            tid = self.path.rsplit("/", 1)[1]
            if tid not in _Stub.tasks:
                return self._json({"error": "not found"}, 404)
            t = _Stub.tasks[tid]
            return self._json({"id": tid, "goal": t["goal"], "state": t["state"], "dry_run": t["dry_run"],
                               "grants": t["grants"], "pending_approval": t.get("pending", ""),
                               "log": [{"time": "t", "event": "created", "detail": "dry run"}]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        body = self._body()
        _Stub.seen.append(("POST", self.path, body))
        if not self._authed():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/tasks":
            if _Stub.kill:
                return self._json({"error": "the kill switch is on"}, 409)
            tid = f"t{len(_Stub.tasks) + 1}"
            _Stub.tasks[tid] = {"goal": body["goal"], "state": "done", "dry_run": body["dry_run"],
                                "grants": body["grants"]}
            return self._json({"id": tid, "goal": body["goal"], "state": "done", "dry_run": body["dry_run"],
                               "grants": body["grants"], "log": []}, 201)
        if self.path == "/api/v1/tasks/stop":  # the caller's own active tasks only; one user in this stub
            stopped = 0
            for t in _Stub.tasks.values():
                if t["state"] in ("queued", "running", "needs_approval"):
                    t["state"] = "cancelled"
                    stopped += 1
            return self._json({"stopped": stopped})
        if self.path.endswith("/cancel"):
            tid = self.path.split("/")[-2]
            if tid not in _Stub.tasks or _Stub.tasks[tid]["state"] not in ("queued", "running", "needs_approval"):
                return self._json({"error": "not found"}, 404)
            _Stub.tasks[tid]["state"] = "cancelled"
            return self._json({"ok": True})
        self._json({"error": "not found"}, 404)

    def do_PUT(self):
        body = self._body()
        _Stub.seen.append(("PUT", self.path, body))
        if not self._authed():
            return self._json({"error": "unauthorized"}, 401)
        if self.path == "/api/v1/kill-switch":  # the global switch needs the admin key; signed-in users get 403
            return self._json({"error": "the global kill switch needs the admin key"}, 403)
        self._json({"error": "not allowed"}, 405)


class StubTaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Stub.kill = False
        _Stub.tasks = {}
        self.api = HttpApi(self.base, device_key="dk_test_device_1")
        self.api._token = "t_ok"

    def test_create_list_get_and_cancel(self):
        task = self.api.create_task("check notes", [{"tool": "fs.read", "args": {}}], ["fs.read"], True)
        self.assertEqual((task.goal, task.dry_run, task.grants), ("check notes", True, ("fs.read",)))
        self.assertEqual([t.id for t in self.api.list_tasks()], [task.id])
        self.assertEqual(self.api.get_task(task.id).log[0].event, "created")
        self.assertFalse(self.api.cancel_task(task.id))  # a finished task is not active, so it cannot be cancelled

    def test_dry_run_is_sent_as_asked(self):
        self.api.create_task("x", [{"tool": "fs.read", "args": {}}], ["fs.read"], False)
        sent = [s for s in _Stub.seen if s[0] == "POST" and s[1] == "/api/v1/tasks"][-1][2]
        self.assertIs(sent["dry_run"], False)

    def test_global_switch_blocks_new_tasks_with_409(self):
        self.assertFalse(self.api.kill_switch().engaged)
        _Stub.kill = True
        try:
            with self.assertRaises(ApiError) as ctx:
                self.api.create_task("x", [{"tool": "fs.read", "args": {}}], ["fs.read"], True)
            self.assertEqual(ctx.exception.status, 409)
        finally:
            _Stub.kill = False

    def test_stop_my_tasks_posts_to_the_stop_route(self):
        _Stub.tasks["t_stop"] = {"goal": "g", "state": "needs_approval", "dry_run": False, "grants": ["fs.delete"]}
        try:
            self.assertEqual(self.api.stop_my_tasks(), 1)
            self.assertEqual(_Stub.seen[-1][:2], ("POST", "/api/v1/tasks/stop"))
            self.assertEqual(_Stub.tasks["t_stop"]["state"], "cancelled")
        finally:
            _Stub.tasks.pop("t_stop", None)

    def test_gone_task_cancel_is_false_not_an_error(self):
        self.assertFalse(self.api.cancel_task("nope"))


class TasksWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def build(self):
        win = MainWindow(make_qsettings(os.path.join(self.tmp.name, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win.sign_in.name.setText("Asha")
        win.sign_in.key.setText("k-123456")
        win.sign_in._submit()
        self.addCleanup(win.close)
        return win

    def test_tasks_screen_is_in_the_nav(self):
        self.assertIn("Tasks", NAV)
        self.assertEqual(NAV.index("Tasks"), 4)

    def test_every_task_row_says_dry_run(self):
        win = self.build()
        win.tasks_view.goal.setText("look at notes")
        win.tasks_view.steps.setPlainText("fs.read")
        win.tasks_view.grants.setText("fs.read")
        win.tasks_view._create()
        texts = [win.tasks_view.list.item(i).text() for i in range(win.tasks_view.list.count())]
        self.assertTrue(any(t.startswith("[DRY RUN] look at notes") for t in texts), texts)
        self.assertIn("nothing runs", win.tasks_view.banner.text())

    def test_bad_step_text_is_shown_and_nothing_is_created(self):
        win = self.build()
        win.tasks_view.goal.setText("x")
        win.tasks_view.steps.setPlainText("fs.write {bad")
        win.tasks_view._create()
        self.assertIn("Line 1", win.tasks_view.form_error.text())
        self.assertEqual(win.tasks_view.list.count(), 0)

    def test_stop_button_stops_my_tasks_and_global_switch_is_read_only(self):
        win = self.build()
        win.api.create_task("delete a file", [{"tool": "fs.delete", "args": {"path": "old.txt"}}],
                            ["fs.delete"], False)
        win.kill_button.click()
        self.assertIn("Stopped 1 of your tasks", win.statusBar().currentMessage())
        self.assertTrue(win.kill_button.isEnabled(), "stopping my tasks never locks my own button")
        win.api._kill = KillSwitch(True, "now", "admin")
        win.refresh_kill()
        self.assertIn("global stop is ON", win.kill_status.text())
        self.assertNotIn("kill off", win.kill_status.text(), "the app must not offer to release it")
        self.assertTrue(win.kill_button.isEnabled())
        self.assertFalse(win.tasks_view.create_button.isEnabled())

    def test_stop_button_is_always_on_the_main_page_and_named_for_my_tasks(self):
        win = self.build()
        self.assertFalse(win.kill_bar.isHidden())
        self.assertEqual(win.kill_button.text(), "Stop all my tasks")
        self.assertEqual(win.kill_button.accessibleName(), "Stop all my tasks")

    def test_tray_entry_is_guarded_when_there_is_no_tray(self):
        win = self.build()
        win.stop_my_tasks()
        self.assertTrue(win.kill_button.isEnabled())  # works the same with or without a tray

    def test_cancel_and_decide_buttons_follow_the_state(self):
        win = self.build()
        win.tasks_view.show_task(MockApi().create_task("x", [{"tool": "fs.read", "args": {}}], ["fs.read"], True))
        self.assertTrue(win.tasks_view.cancel.isEnabled() is False)  # done tasks cannot be cancelled
        self.assertFalse(win.tasks_view.approve.isEnabled())


if __name__ == "__main__":
    unittest.main()
