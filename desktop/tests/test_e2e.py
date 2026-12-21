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

from mahiki_desktop.api import ApiError, HttpApi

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
        out = subprocess.run([sys.executable, "-m", "mahiki", "adduser", "Asha"], cwd=BACKEND, env=env,
                             capture_output=True, text=True, timeout=60, check=True).stdout
        match = re.search(r"(k_[A-Za-z0-9_-]+)", out)  # key is read here, never printed
        cls.key = match.group(1)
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
