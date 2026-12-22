"""serve takes the data folder lock; a restore or a second server is refused while it is held."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mahiki.backup as B
from mahiki import __main__ as cli
from mahiki import serverlock
from mahiki.serverlock import DataLock, LockHeld, clear_marker, marker_path, startup_problem, write_marker
from tests.backup_key import KEY, stop_test_key, use_test_key
from tests.test_backup import make_home


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


class ServeLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        make_home(self.home)
        self.archive = B.create_backup(self.home, self.root / "bk")

    def tearDown(self):
        self.tmp.cleanup()

    @unittest.skipIf(os.name == "nt", "no POSIX modes")
    def test_a_server_that_cannot_write_beside_its_folder_still_locks_it(self) -> None:
        real = serverlock._lock

        def no_write_beside(path):
            if path == serverlock.lock_path(self.home):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)

        self.home.mkdir(exist_ok=True)
        with mock.patch.object(serverlock, "_lock", no_write_beside):
            server = DataLock(self.home).acquire()
        with self.assertRaises(LockHeld):  # an owner who can write there sees the server too
            DataLock(self.home).acquire()
        server.release()
        DataLock(self.home).acquire().release()

    def test_a_second_lock_in_the_same_folder_is_refused(self):
        with DataLock(self.home):
            with self.assertRaises(LockHeld):
                DataLock(self.home).acquire()

    def test_restore_is_refused_while_the_server_holds_the_lock(self):
        with DataLock(self.home):
            with self.assertRaises(B.RestoreRefused):
                B.restore_backup(self.archive, self.home, overwrite=True, key=KEY)
        # nothing was moved
        self.assertTrue((self.home / "users").exists() or any(self.home.iterdir()))

    def test_serve_refuses_while_another_process_holds_the_lock(self):
        with DataLock(self.home):
            with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
                self.assertEqual(cli.main(["serve", "--port", "0"]), 2)

    def test_a_leftover_restore_marker_stops_serve(self):
        write_marker(self.home, "old-folder")
        try:
            self.assertIn("restore did not finish", startup_problem(self.home))
            with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
                self.assertEqual(cli.main(["serve", "--port", "0"]), 2)
        finally:
            clear_marker(self.home)
        self.assertIsNone(startup_problem(self.home))

    def test_any_command_that_opens_the_folder_stops_on_a_leftover_marker(self):
        write_marker(self.home, "old-folder")
        try:
            with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
                self.assertEqual(cli.main(["kill", "status"]), 2)
        finally:
            clear_marker(self.home)

    def test_a_crash_between_the_two_renames_leaves_a_marker_that_stops_serve(self):
        existing = self.root / "existing"
        make_home(existing)
        real_replace = os.replace
        calls = {"n": 0}

        def crash_on_second(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated crash between renames")
            return real_replace(src, dst)

        with mock.patch.object(B.os, "replace", side_effect=crash_on_second):
            with self.assertRaises(OSError):
                B.restore_backup(self.archive, existing, overwrite=True, key=KEY)
        self.assertTrue(marker_path(existing).is_file())
        self.assertIn("restore did not finish", startup_problem(existing))
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(existing)}):
            self.assertEqual(cli.main(["serve", "--port", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
