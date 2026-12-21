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
import urllib.request

from mahiki_desktop.api import LOCKED, SESSION_ENDED, ApiError, HttpApi

BACKEND = os.environ.get("MAHIKI_BACKEND_DIR", "")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(BACKEND and os.path.isdir(BACKEND), "set MAHIKI_BACKEND_DIR to run the live test")
class LiveServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="mahiki-e2e-")
        env = dict(os.environ, MAHIKI_HOME=cls.home)
        cls.keys = {}
        for name in ("Asha", "Ben", "Cy"):
            out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", name], cwd=BACKEND, env=env,
                                 capture_output=True, text=True, timeout=60, check=True).stdout
            cls.keys[name] = re.search(r"(k_[A-Za-z0-9_-]+)", out).group(1)  # read here, never printed
        cls.key = cls.keys["Asha"]
        cls.port = free_port()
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
        asha = HttpApi(self.base)
        self.assertTrue(asha.login("Asha", self.key))
        ben = HttpApi(self.base)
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
        self.assertFalse(ben.decide(pending[0].id, True))
        self.assertTrue(os.path.exists(target), "Ben must not be able to approve Asha's delete")

        self.assertTrue(asha.decide(pending[0].id, True))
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
        api = HttpApi(self.base)
        for _ in range(5):
            self.assertFalse(api.login("Cy", "k_wrong"))
        with self.assertRaises(ApiError) as ctx:
            HttpApi(self.base).login("Cy", self.keys["Cy"])  # the right key is refused too
        self.assertEqual(str(ctx.exception), LOCKED)
        self.assertEqual(ctx.exception.status, 429)

    def test_logout_ends_the_session_on_the_server(self):
        api = HttpApi(self.base)
        self.assertTrue(api.login("Ben", self.keys["Ben"]))
        api.facts()  # works before logout
        old_token = api._token
        api.logout()
        with self.assertRaises(ApiError) as ctx:
            api.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)
        # The old token must also be dead on the server, not just forgotten by the client.
        replay = HttpApi(self.base)
        replay._token = old_token
        with self.assertRaises(ApiError) as ctx:
            replay.facts()
        self.assertEqual(str(ctx.exception), SESSION_ENDED)

    def test_status_and_conversations_live(self):
        api = HttpApi(self.base)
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
        wrong = HttpApi(self.base)
        self.assertFalse(wrong.login("Asha", "k_wrong"))

        api = HttpApi(self.base)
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
        self.assertFalse(api.decide(999999, True))

        # rules: read, write, read back
        api.set_rules("Answer in short bullets.")
        self.assertEqual(api.get_rules(), "Answer in short bullets.")

        # a dead session is refused, not silently retried
        dead = HttpApi(self.base)
        with self.assertRaises(ApiError):
            dead.facts()


if __name__ == "__main__":
    unittest.main()
