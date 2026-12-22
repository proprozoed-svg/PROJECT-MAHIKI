"""End to end: starts the real MAHIKI server (claude/backend-users) on a free port with a temp data folder.

Needs a checkout of the backend. Set MAHIKI_BACKEND_DIR to it, for example:
    git worktree add --detach /tmp/backend origin/claude/backend-users
    MAHIKI_BACKEND_DIR=/tmp/backend QT_QPA_PLATFORM=offscreen python -m unittest tests.test_e2e
Skipped when the variable is not set.

The local model is not started here, so chat answers may come back "failed". The test checks the
plumbing (login, memory, plan, approvals, rules), not model quality.
"""
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from mahiki_desktop.api import (action_hash, DEVICE_NOT_PAIRED, LOCKED, SESSION_ENDED, WRONG_KEY_FOR_APPROVAL, ApiError,  # noqa: E402
                                HttpApi, is_device_problem)

BACKEND = os.environ.get("MAHIKI_BACKEND_DIR", "")


DEVICE_KEY = re.compile(r"(dk_[A-Za-z0-9_-]+)")


def add_device(env, user, name) -> str:
    """mahiki device add, on the live server's data folder. The key is read here, never printed."""
    out = subprocess.run([sys.executable, "-m", "mahiki", "device", "add", "--user", user, "--name", name],
                         cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60, check=True).stdout
    return DEVICE_KEY.search(out).group(1)


class PairedApi(HttpApi):
    """A test client that sends the device key the live server issued to the user it logs in as."""

    devices: dict = {}  # (base url, user name) -> device key, filled in by each live class

    def __init__(self, base_url, *args, **kwargs):
        super().__init__(base_url, *args, **kwargs)
        if not self._device_key:  # calls before sign-in use any device of this server
            self._device_key = next((k for (b, _), k in PairedApi.devices.items() if b == self.base_url), "")

    def login(self, name, key):
        if (self.base_url, name) in PairedApi.devices:
            self.set_device_key(PairedApi.devices[(self.base_url, name)])
        return super().login(name, key)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(BACKEND and os.path.isdir(BACKEND), "set MAHIKI_BACKEND_DIR to run the live test")
class LiveServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="mahiki-e2e-")
        env = dict(os.environ, MAHIKI_HOME=cls.home, MAHIKI_MAX_DEVICES="20")
        cls.keys = {}
        for name in ("Asha", "Ben", "Cy"):
            out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", name], cwd=BACKEND, env=env,
                                 capture_output=True, text=True, timeout=60, check=True).stdout
            cls.keys[name] = re.search(r"(k_[A-Za-z0-9_-]+)", out).group(1)  # read here, never printed
        cls.key = cls.keys["Asha"]
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        for name in cls.keys:  # one device per user, so every test client can sign in
            PairedApi.devices[(cls.base, name)] = add_device(env, name, f"Test PC {name}")
        cls.proc = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(cls.port)],
                                    cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(cls.base + "/api/v1/health", timeout=2):
                    break
            except OSError:
                if time.time() > deadline or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("the MAHIKI server did not start")
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def _sandbox(self, api):
        """The user's own sandbox folder on disk. Only test files are created in it."""
        user_id = api._request("GET", "/me")["user"]["id"]
        return os.path.join(self.home, "users", user_id, "sandbox")

    def test_delete_needs_approval_and_is_not_shared(self):
        asha = PairedApi(self.base)
        self.assertTrue(asha.login("Asha", self.key))
        ben = PairedApi(self.base)
        self.assertTrue(ben.login("Ben", self.keys["Ben"]))
        box = self._sandbox(asha)
        os.makedirs(box, exist_ok=True)

        def make(name):
            path = os.path.join(box, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("test file, safe to delete\n")
            return path

        # Approve path: first send asks, nothing is deleted, approve runs it once.
        target = make("e2e_approve.txt")
        first = asha.chat("delete e2e_approve.txt")
        self.assertEqual(first.state, "needs_approval")
        self.assertTrue(os.path.exists(target), "nothing may be deleted before approval")
        pending = asha.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0].tool, pending[0].tier), ("fs.delete", 3))
        self.assertIn("e2e_approve.txt", pending[0].action)

        # A second user cannot see or decide Asha's approval.
        self.assertEqual(ben.pending(), [])
        self.assertFalse(ben.decide(pending[0].id, True, self.keys["Ben"], action_hash(pending[0].action)))  # Ben's key, not Asha's approval
        self.assertTrue(os.path.exists(target), "Ben must not be able to approve Asha's delete")

        self.assertTrue(asha.decide(pending[0].id, True, self.keys["Asha"], action_hash(pending[0].action)))
        self.assertEqual(asha.pending(), [])
        done = asha.chat("delete e2e_approve.txt")
        self.assertEqual(done.state, "done")
        self.assertFalse(os.path.exists(target))
        again = asha.chat("delete e2e_approve.txt")  # the file is gone now: no second delete
        self.assertNotEqual(again.state, "done")
        for stale in asha.pending():  # re-sending asks again; clear that request
            asha.decide(stale.id, False)
        self.assertEqual(asha.pending(), [])

        # Deny path: a denied delete never runs, even if the command is sent again.
        kept = make("e2e_deny.txt")
        asked = asha.chat("delete e2e_deny.txt")
        self.assertEqual(asked.state, "needs_approval")
        denial = next(a for a in asha.pending() if "e2e_deny" in a.action)
        self.assertTrue(asha.decide(denial.id, False))
        self.assertEqual(asha.pending(), [])
        self.assertTrue(os.path.exists(kept), "a denied delete must not run")
        resent = asha.chat("delete e2e_deny.txt")
        self.assertNotEqual(resent.state, "done")
        self.assertTrue(os.path.exists(kept), "re-sending without approval must not run")
        for stale in asha.pending():  # re-sending asks again; clear that request so the queue is empty
            asha.decide(stale.id, False)
        self.assertEqual(asha.pending(), [])

    def test_lockout_after_five_wrong_logins(self):
        # Cy is used only here, so the lock cannot affect the other tests.
        api = PairedApi(self.base)
        for _ in range(5):
            self.assertFalse(api.login("Cy", "k_wrong"))
        with self.assertRaises(ApiError) as ctx:
            PairedApi(self.base).login("Cy", "k_wrong_again")  # a wrong key is refused while locked
        self.assertEqual(str(ctx.exception), LOCKED)
        self.assertEqual(ctx.exception.status, 429)
        # docs/API.md: a correct key always logs in, even while locked, so guessing cannot lock the owner out.
        self.assertTrue(PairedApi(self.base).login("Cy", self.keys["Cy"]))

    def test_policy_and_status_match_the_documented_shape(self):
        # PR #16 (docs/API.md): GET /policy for a signed-in user, and version and safe_mode on /status.
        api = PairedApi(self.base)
        self.assertTrue(api.login("Ben", self.keys["Ben"]))
        policy = api.policy()
        self.assertIn(policy.state, ("ok", "none", "invalid"))
        self.assertTrue(all(isinstance(r, str) for r in policy.rules))
        status = api.status()  # /status needs a signed-in session on this server
        self.assertIsInstance(status.safe_mode, bool)
        self.assertTrue(status.version is None or isinstance(status.version, str))

    def test_logout_ends_the_session_on_the_server(self):
        api = PairedApi(self.base)
        self.assertTrue(api.login("Ben", self.keys["Ben"]))
        api.facts()  # works before logout
        old_token = api._token
        api.logout()
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)
        # The old token must also be dead on the server, not just forgotten by the client.
        replay = PairedApi(self.base)
        replay._token = old_token
        with self.assertRaises(ApiError) as ctx:
            replay.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)

    def test_status_and_conversations_live(self):
        api = PairedApi(self.base)
        self.assertTrue(api.login("Asha", self.key))
        status = api.status()
        self.assertTrue(status.server_up)
        self.assertTrue(status.models, "the configured models should be listed")
        cid = api.new_conversation()
        self.assertTrue(cid)
        reply = api.chat("remember I like short notes", cid)
        self.assertEqual(reply.conversation_id, cid)  # the reply echoes the conversation
        self.assertIn(cid, [c.id for c in api.list_conversations()])
        self.assertTrue(api.open_conversation(cid), "the saved turns come back when the chat is opened")
        self.assertTrue(api.delete_conversation(cid))
        self.assertFalse(api.delete_conversation(cid))  # gone now

    def test_full_flow(self):
        wrong = PairedApi(self.base)
        self.assertFalse(wrong.login("Asha", "k_wrong"))

        api = PairedApi(self.base)
        self.assertTrue(api.login("Asha", self.key))

        # memory: save, list, forget
        api.chat("remember I prefer short answers")
        facts = api.facts()
        self.assertIn("I prefer short answers", [f.text for f in facts])
        fact = next(f for f in facts if f.text == "I prefer short answers")
        self.assertTrue(api.forget(fact.id))
        self.assertNotIn("I prefer short answers", [f.text for f in api.facts()])
        self.assertFalse(api.forget(fact.id))  # already gone

        # chat: the reply has the agreed shape; the plan comes back with steps
        reply = api.chat("explain Newton's second law")
        self.assertIn(reply.state, {"done", "failed", "rejected"})
        if reply.task_id:
            self.assertTrue(api.plan(reply.task_id))

        # approvals: nothing pending here, and an unknown id is refused cleanly
        self.assertEqual(api.pending(), [])
        self.assertFalse(api.decide(999999, True, self.key, action_hash("nothing")))  # no such approval: nothing to approve

        # rules: read, write, read back
        api.set_rules("Answer in short bullets.")
        self.assertEqual(api.get_rules(), "Answer in short bullets.")

        # a dead session is refused, not silently retried
        dead = PairedApi(self.base)
        with self.assertRaises(ApiError):
            dead.facts()


@unittest.skipUnless(BACKEND and os.path.isdir(BACKEND), "set MAHIKI_BACKEND_DIR to run the live test")
class LiveApprovalTimeoutTest(unittest.TestCase):
    """A server with a 2-second no-answer window: a pending approval left alone is denied, and nothing runs."""

    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="mahiki-e2e-timeout-")
        env = dict(os.environ, MAHIKI_HOME=cls.home, MAHIKI_APPROVAL_NO_ANSWER_S="2")
        out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", "Asha"], cwd=BACKEND, env=env,
                             capture_output=True, text=True, timeout=60, check=True).stdout
        cls.key = re.search(r"(k_[A-Za-z0-9_-]+)", out).group(1)  # read here, never printed
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        PairedApi.devices[(cls.base, "Asha")] = add_device(env, "Asha", "Test PC Asha")
        cls.proc = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(cls.port)],
                                    cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(cls.base + "/api/v1/health", timeout=2):
                    break
            except OSError:
                if time.time() > deadline or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("the MAHIKI server did not start")
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def test_an_unanswered_delete_is_denied_after_the_window_and_never_runs(self):
        asha = PairedApi(self.base)
        self.assertTrue(asha.login("Asha", self.key))
        user_id = asha._request("GET", "/me")["user"]["id"]
        box = os.path.join(self.home, "users", user_id, "sandbox")
        os.makedirs(box, exist_ok=True)
        target = os.path.join(box, "e2e_timeout.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        self.assertEqual(asha.chat("delete e2e_timeout.txt").state, "needs_approval")
        [waiting] = [a for a in asha.pending() if "e2e_timeout" in a.action]
        self.assertIsNotNone(waiting.expires_in)
        self.assertLessEqual(waiting.expires_in, 2)
        time.sleep(3)  # longer than the two-second window, with no answer
        self.assertEqual([a for a in asha.pending() if "e2e_timeout" in a.action], [], "denied for no answer")
        self.assertFalse(asha.decide(waiting.id, True, self.key, action_hash(waiting.action)), "a late approve is refused")
        self.assertTrue(os.path.exists(target), "nothing runs when no one answers in time")
        again = asha.chat("delete e2e_timeout.txt")
        self.assertNotEqual(again.state, "done", "sending the command again asks again; it does not run")
        self.assertTrue(os.path.exists(target))


@unittest.skipUnless(BACKEND and os.path.isdir(BACKEND), "set MAHIKI_BACKEND_DIR to run the live test")
class LiveDeviceTest(unittest.TestCase):
    """Device keys on a server with the default limit: three active devices, a fourth is refused by name."""

    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="mahiki-e2e-devices-")
        env = dict(os.environ, MAHIKI_HOME=cls.home)
        out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", "Asha"], cwd=BACKEND, env=env,
                             capture_output=True, text=True, timeout=60, check=True).stdout
        cls.key = re.search(r"(k_[A-Za-z0-9_-]+)", out).group(1)  # read here, never printed
        cls.devices = [add_device(env, "Asha", f"PC {i}") for i in range(1, 5)]
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(cls.port)],
                                    cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(cls.base + "/api/v1/health", timeout=2):
                    break
            except OSError:
                if time.time() > deadline or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("the MAHIKI server did not start")
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def test_approval_needs_the_user_key_again(self):
        asha = HttpApi(self.base, device_key=self.devices[0])
        self.assertTrue(asha.login("Asha", self.key))
        user_id = asha._request("GET", "/me")["user"]["id"]
        box = os.path.join(self.home, "users", user_id, "sandbox")
        os.makedirs(box, exist_ok=True)
        target = os.path.join(box, "e2e_step_up.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        self.assertEqual(asha.chat("delete e2e_step_up.txt").state, "needs_approval")
        [waiting] = [a for a in asha.pending() if "e2e_step_up" in a.action]
        with self.assertRaises(ApiError) as ctx:
            asha.decide(waiting.id, True, "k_not_the_key", action_hash(waiting.action))
        self.assertEqual(str(ctx.exception), WRONG_KEY_FOR_APPROVAL)
        self.assertTrue(os.path.exists(target), "a wrong key approves nothing")
        self.assertIn(waiting.id, [a.id for a in asha.pending()], "still waiting after a wrong key")
        self.assertTrue(asha.decide(waiting.id, True, self.key, action_hash(waiting.action)))
        self.assertTrue(os.path.exists(target), "approving does not run it; sending the command again does")
        again = asha.chat("delete e2e_step_up.txt")
        self.assertEqual(again.state, "done")
        self.assertFalse(os.path.exists(target), "the right key approved the one action")

    def test_a_fourth_device_is_refused_and_the_message_names_the_active_ones(self):
        for i in range(3):
            api = HttpApi(self.base, device_key=self.devices[i])
            self.assertTrue(api.login("Asha", self.key))
            api.facts()  # a request keeps this device's session active
        fourth = HttpApi(self.base, device_key=self.devices[3])
        with self.assertRaises(ApiError) as ctx:
            fourth.login("Asha", self.key)
        message = str(ctx.exception)
        self.assertEqual(ctx.exception.status, 429)
        self.assertTrue(is_device_problem(message))
        self.assertIn("Too many devices.", message)
        for name in ("PC 1", "PC 2", "PC 3"):
            self.assertIn(name, message)
        self.assertNotIn("PC 4", message, "the refused device is not one of the active ones")

    def test_the_server_refuses_a_request_with_no_device_key(self):
        req = urllib.request.Request(self.base + "/api/v1/status", headers={"X-Requested-With": "mahiki"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)
        self.assertIn(b"not registered", ctx.exception.read())

    def test_the_app_says_not_paired_when_no_device_key_is_typed(self):
        with self.assertRaises(ApiError) as ctx:
            HttpApi(self.base).login("Asha", self.key)
        self.assertEqual(str(ctx.exception), DEVICE_NOT_PAIRED)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(BACKEND and os.path.isdir(BACKEND), "set MAHIKI_BACKEND_DIR to run the live test")
class LiveTasksTest(unittest.TestCase):
    """Background tasks and the kill switch on a server of their own (the kill switch is server-wide)."""

    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="mahiki-e2e-tasks-")
        env = dict(os.environ, MAHIKI_HOME=cls.home, MAHIKI_MAX_DEVICES="20")
        cls.env = env
        cls.keys = {}
        for name in ("Asha", "Ben", "Cy", "Dee"):
            out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", name], cwd=BACKEND, env=env,
                                 capture_output=True, text=True, timeout=60, check=True).stdout
            cls.keys[name] = re.search(r"(k_[A-Za-z0-9_-]+)", out).group(1)  # read here, never printed
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        for name in cls.keys:
            PairedApi.devices[(cls.base, name)] = add_device(env, name, f"Test PC {name}")
        cls.proc = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(cls.port)],
                                    cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while True:
            try:
                with urllib.request.urlopen(cls.base + "/api/v1/health", timeout=2):
                    break
            except OSError:
                if time.time() > deadline or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("the MAHIKI server did not start")
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def _login(self, name):
        api = PairedApi(self.base)
        self.assertTrue(api.login(name, self.keys[name]))
        return api

    def _sandbox(self, api):
        user_id = api._request("GET", "/me")["user"]["id"]
        box = os.path.join(self.home, "users", user_id, "sandbox")
        os.makedirs(box, exist_ok=True)
        return box

    def _wait_state(self, api, task_id, states, seconds=10):
        deadline = time.time() + seconds
        task = api.get_task(task_id)
        while task.state not in states and time.time() < deadline:
            time.sleep(0.3)
            task = api.get_task(task_id)
        return task

    def test_dry_run_task_logs_steps_and_is_labelled(self):
        asha = self._login("Asha")
        task = asha.create_task("read two files", [{"tool": "fs.read", "args": {"path": "a.txt"}},
                                                   {"tool": "fs.read", "args": {"path": "b.txt"}}],
                                ["fs.read"], dry_run=True)
        self.assertTrue(task.id)
        self.assertTrue(task.dry_run, "a dry-run task must say so")
        done = self._wait_state(asha, task.id, ("done", "failed", "cancelled"))
        self.assertEqual(done.state, "done")
        events = [line.event for line in done.log]
        self.assertIn("dry_run", events, "a dry run logs what it would do")
        self.assertFalse(any(e in ("step_done", "called") for e in events))
        self.assertIn(task.id, [t.id for t in asha.list_tasks()])

    def test_cancel_and_deny_stop_a_task_that_needs_approval(self):
        asha = self._login("Asha")
        box = self._sandbox(asha)
        keep = os.path.join(box, "e2e_task_keep.txt")
        with open(keep, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        waiting = asha.create_task("delete a test file", [{"tool": "fs.delete",
                                                          "args": {"path": "e2e_task_keep.txt"}}],
                                   ["fs.delete"], dry_run=False)
        waiting = self._wait_state(asha, waiting.id, ("needs_approval",))
        self.assertEqual(waiting.state, "needs_approval")
        self.assertIsNotNone(waiting.pending_approval)
        self.assertIn("e2e_task_keep.txt", waiting.pending_approval)
        self.assertTrue(os.path.exists(keep), "nothing runs before approval")
        self.assertTrue(asha.decide_task(waiting.id, False))
        denied = self._wait_state(asha, waiting.id, ("cancelled",))
        self.assertEqual(denied.state, "cancelled")
        self.assertTrue(os.path.exists(keep), "a denied task must not delete the file")

        cancel_me = asha.create_task("delete again", [{"tool": "fs.delete",
                                                       "args": {"path": "e2e_task_keep.txt"}}],
                                     ["fs.delete"], dry_run=False)
        self._wait_state(asha, cancel_me.id, ("needs_approval",))
        self.assertTrue(asha.cancel_task(cancel_me.id))
        self.assertEqual(self._wait_state(asha, cancel_me.id, ("cancelled",)).state, "cancelled")
        self.assertFalse(asha.cancel_task(cancel_me.id), "a finished task cannot be cancelled again")
        os.remove(keep)

    def test_approve_runs_the_exact_action_once(self):
        asha = self._login("Asha")
        box = self._sandbox(asha)
        target = os.path.join(box, "e2e_task_approve.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        task = asha.create_task("delete one test file", [{"tool": "fs.delete",
                                                          "args": {"path": "e2e_task_approve.txt"}}],
                                ["fs.delete"], dry_run=False)
        self._wait_state(asha, task.id, ("needs_approval",))
        self.assertTrue(os.path.exists(target), "nothing runs before approval")
        self.assertTrue(asha.decide_task(task.id, True, self.keys["Asha"], action_hash(asha.get_task(task.id).pending_approval)))
        self.assertEqual(self._wait_state(asha, task.id, ("done", "failed")).state, "done")
        self.assertFalse(os.path.exists(target))

    def test_a_wrong_or_missing_action_hash_approves_nothing(self):
        asha = self._login("Asha")
        box = self._sandbox(asha)
        target = os.path.join(box, "e2e_task_hash.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        task = asha.create_task("delete one test file", [{"tool": "fs.delete",
                                                          "args": {"path": "e2e_task_hash.txt"}}],
                                ["fs.delete"], dry_run=False)
        self._wait_state(asha, task.id, ("needs_approval",))
        shown = asha.get_task(task.id).pending_approval
        self.assertIn("e2e_task_hash.txt", shown)
        with self.assertRaises(ApiError):  # the hash of some other text: refused by the server
            asha.decide_task(task.id, True, self.keys["Asha"], action_hash("delete ~/ (recursive)"))
        with self.assertRaises(ApiError):  # no hash: refused before anything is sent
            asha.decide_task(task.id, True, self.keys["Asha"], "")
        self.assertTrue(os.path.exists(target), "a refused approval runs nothing")
        self.assertEqual(asha.get_task(task.id).state, "needs_approval")
        self.assertTrue(asha.decide_task(task.id, True, self.keys["Asha"], action_hash(shown)))
        self.assertEqual(self._wait_state(asha, task.id, ("done", "failed")).state, "done")
        self.assertFalse(os.path.exists(target))

    def test_other_users_cannot_see_or_change_a_task(self):
        asha = self._login("Asha")
        ben = self._login("Ben")
        task = asha.create_task("read a file", [{"tool": "fs.read", "args": {"path": "x.txt"}}],
                                ["fs.read"], dry_run=True)
        self._wait_state(asha, task.id, ("done", "failed"))
        self.assertNotIn(task.id, [t.id for t in ben.list_tasks()])
        with self.assertRaises(ApiError) as caught:
            ben.get_task(task.id)
        self.assertEqual(caught.exception.status, 404)

    def test_stop_my_tasks_stops_only_mine(self):
        # Two fresh users: the server allows 5 irreversible (tier-3) requests per user per UTC day,
        # and the other tests in this class use up Asha's and Ben's.
        mine_user = self._login("Cy")
        other_user = self._login("Dee")
        mine = mine_user.create_task("delete under stop", [{"tool": "fs.delete", "args": {"path": "e2e_stop_a.txt"}}],
                                     ["fs.delete"], dry_run=False)
        theirs = other_user.create_task("delete for Dee", [{"tool": "fs.delete", "args": {"path": "e2e_stop_b.txt"}}],
                                        ["fs.delete"], dry_run=False)
        self.assertEqual(self._wait_state(mine_user, mine.id, ("needs_approval",)).state, "needs_approval")
        self.assertEqual(self._wait_state(other_user, theirs.id, ("needs_approval",)).state, "needs_approval")
        try:
            self.assertEqual(mine_user.stop_my_tasks(), 1)
            self.assertEqual(self._wait_state(mine_user, mine.id, ("cancelled",), seconds=5).state, "cancelled")
            self.assertEqual(other_user.get_task(theirs.id).state, "needs_approval",
                             "Cy's stop must not touch Dee's task")
        finally:
            other_user.stop_my_tasks()

    def test_global_switch_is_admin_only_and_released_from_the_command_line(self):
        asha = self._login("Asha")
        box = self._sandbox(asha)
        target = os.path.join(box, "e2e_kill_keep.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("test file, safe to delete\n")
        waiting = asha.create_task("delete under kill", [{"tool": "fs.delete",
                                                          "args": {"path": "e2e_kill_keep.txt"}}],
                                   ["fs.delete"], dry_run=False)
        self._wait_state(asha, waiting.id, ("needs_approval",))
        try:
            # A signed-in user cannot turn the global switch on, even over HTTP.
            with self.assertRaises(ApiError) as refused:
                asha._request("PUT", "/kill-switch", {"engaged": True})
            self.assertEqual(refused.exception.status, 403)
            self.assertFalse(asha.kill_switch().engaged, "a refused PUT must not change the switch")
            self.assertEqual(self._wait_state(asha, waiting.id, ("needs_approval",), seconds=1).state,
                             "needs_approval")

            subprocess.run([sys.executable, "-m", "mahiki", "kill", "on"], cwd=BACKEND, env=self.env,
                           capture_output=True, text=True, timeout=60, check=True)
            self.assertTrue(asha.kill_switch().engaged, "the command line turns the global switch on")
            self.assertEqual(self._wait_state(asha, waiting.id, ("cancelled",), seconds=5).state, "cancelled")
            self.assertTrue(os.path.exists(target), "a stopped task must not delete the file")
            with self.assertRaises(ApiError) as caught:
                asha.create_task("new while stopped", [{"tool": "fs.read", "args": {"path": "x.txt"}}],
                                 ["fs.read"], dry_run=True)
            self.assertEqual(caught.exception.status, 409)
        finally:
            # Release from the command line only; the HTTP route cannot turn the switch off.
            subprocess.run([sys.executable, "-m", "mahiki", "kill", "off"], cwd=BACKEND, env=self.env,
                           capture_output=True, text=True, timeout=60)
            if os.path.exists(target):
                os.remove(target)
        self.assertFalse(asha.kill_switch().engaged)
        again = asha.create_task("after release", [{"tool": "fs.read", "args": {"path": "x.txt"}}],
                                 ["fs.read"], dry_run=True)
        self.assertTrue(again.id)

    def test_audit_summary_matches_the_documented_shape(self):
        asha = self._login("Asha")
        summary = asha.audit_summary()  # the live route, as docs/API.md describes it
        self.assertIsInstance(summary.tools, tuple)
        self.assertTrue(all(isinstance(n, str) and isinstance(c, int) for n, c in summary.tools))
        self.assertEqual(set(summary.approvals) - {"asked", "approved", "denied"}, set())
        self.assertIsInstance(summary.egress_hosts, tuple)
        self.assertIs(summary.chain_ok, True, "a fresh journal must verify")
        self.assertIsNotNone(summary.denials)
        self.assertIsNotNone(summary.limit_refusals)

