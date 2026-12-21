"""Apps the server opens: the kill switch stops the whole tree (Linux, real processes, skipped elsewhere),
and a live owner's lease is not reclaimed after a clock jump (fix #24)."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from mahiki.background import BackgroundStore
from mahiki.desktop_x11 import KILL_GRACE_S, SubprocessRunner, X11Backend, marked_pids

LINUX = os.path.isdir("/proc") and shutil.which("sh") is not None


@unittest.skipUnless(LINUX, "needs Linux /proc and sh")
class TreeKill(unittest.TestCase):
    def test_a_detached_grandchild_is_stopped_by_the_kill_switch(self) -> None:
        runner = SubprocessRunner()
        # The child starts a grandchild in its own session, then exits: the grandchild is reparented.
        proc = runner.spawn(["sh", "-c", "(setsid sleep 120 &) ; sleep 120"])
        token = proc.mahiki_token
        time.sleep(0.5)
        self.assertGreaterEqual(len(marked_pids(token)), 2)
        backend = X11Backend({}, runner=runner, which=lambda n: "/x")
        backend._spawned = [proc]
        backend.stop_spawned()
        time.sleep(KILL_GRACE_S + 1.5)
        self.assertEqual(marked_pids(token), [], "a process of the app survived the kill switch")


class LiveOwner(unittest.TestCase):
    def test_a_clock_jump_does_not_reclaim_a_live_owner(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bg.db"
            owner_store = BackgroundStore(path)
            tid = owner_store.create("alice", {"goal": "g", "steps": [{"tool": "fs.write", "args": {}}],
                                               "grants": ["fs.write"], "app_scope": [], "dry_run": False,
                                               "max_steps": 5, "max_seconds": 60, "max_retries": 2})
            live = f"{os.getpid()}-abc"  # this process is alive, so its lease is not expired by a clock check
            self.assertTrue(owner_store.mark_running(tid, live))
            other = BackgroundStore(path, clock=lambda: time.time() + 3600)  # the clock has jumped an hour
            self.assertEqual(other.recover(), 0)
            self.assertEqual(other._row(tid)["state"], "running")
            owner_store.close()
            other.close()


if __name__ == "__main__":
    unittest.main()
