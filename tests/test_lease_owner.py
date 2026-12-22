"""#24 and #55: owners carry pid and boot; a dead owner is reclaimed at once; a live one never is."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from mahiki import background
from mahiki.background import BackgroundStore, _boot_tag, _owner_alive, _owner_parts

TASK = {"goal": "g", "steps": [{"tool": "fs.write", "args": {}}], "grants": ["fs.write"], "app_scope": [],
        "dry_run": False, "max_steps": 5, "max_seconds": 60, "max_retries": 2}


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid  # exited and reaped: nothing runs under this pid now


class LeaseOwnerTests(unittest.TestCase):
    def test_owner_name_carries_pid_and_boot(self) -> None:
        pid, boot = _owner_parts(f"{os.getpid()}-{_boot_tag()}-abc")
        self.assertEqual(pid, os.getpid())
        self.assertEqual(boot, _boot_tag())

    def test_old_style_owner_still_parses(self) -> None:
        self.assertEqual(_owner_parts(f"{os.getpid()}-abc"), (os.getpid(), None))

    def test_no_pid_means_not_alive(self) -> None:
        self.assertFalse(_owner_alive("process-A"))
        self.assertFalse(_owner_alive(None))

    def test_pid_from_another_boot_is_not_alive(self) -> None:
        if _boot_tag() == "noboot":
            self.skipTest("no boot id on this system")
        self.assertFalse(_owner_alive(f"{os.getpid()}-ffffffffffffffff-abc"))

    def test_dead_owner_is_reclaimed_without_waiting_for_the_lease(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bg.db"
            store = BackgroundStore(path)
            tid = store.create("alice", dict(TASK))
            dead = f"{_dead_pid()}-{_boot_tag()}-x"
            self.assertTrue(store.mark_running(tid, dead))
            store.db.execute("UPDATE bg_tasks SET lease_until = ? WHERE id = ?", (time.time() + 600, tid))
            store.db.commit()
            self.assertEqual(store.recover(), 1)
            self.assertEqual(store._row(tid)["state"], "queued")
            store.close()

    def test_live_owner_is_kept_even_with_an_expired_lease(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            store = BackgroundStore(Path(d) / "bg.db")
            tid = store.create("alice", dict(TASK))
            self.assertTrue(store.mark_running(tid, f"{os.getpid()}-{_boot_tag()}-y"))
            store.db.execute("UPDATE bg_tasks SET lease_until = 0 WHERE id = ?", (tid,))
            store.db.commit()
            self.assertEqual(store.recover(), 0)
            self.assertEqual(store._row(tid)["state"], "running")
            store.close()


if __name__ == "__main__":
    unittest.main()
