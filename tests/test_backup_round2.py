"""Round 2 blockers: a40d same-disk offsite, a40e2 schtasks &, n07 locked database, a23 triggers,
a19 size check before reading, a40f scrypt cost and passphrase minimum."""

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import mahiki.backup as B
from mahiki import export as export_mod
from mahiki.schedule import render_all
from tests.backup_key import stop_test_key, use_test_key
from tests.test_backup import make_home


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


class Round2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        make_home(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_n07_a_database_held_exclusively_fails_the_backup_instead_of_hanging(self):
        db = next(self.home.rglob("memory.db"))
        holder = sqlite3.connect(str(db), isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            started = time.monotonic()
            with mock.patch.object(B, "DB_COPY_DEADLINE_S", 1):
                with self.assertRaises(B.BackupError) as ctx:
                    B.create_backup(self.home, self.root / "bk")
            self.assertLess(time.monotonic() - started, 20)
            self.assertIn("stayed locked", str(ctx.exception))
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(list((self.root / "bk").glob("mahiki-backup-*")) if (self.root / "bk").exists() else [], [])

    def test_a40d_offsite_on_the_same_disk_is_refused_by_default(self):
        archive = B.create_backup(self.home, self.root / "bk")
        drive = self.root / "empty-mount-point"  # what an unmounted drive looks like: an empty folder here
        drive.mkdir()
        with self.assertRaises(B.BackupError) as ctx:
            B.copy_offsite(archive, drive)
        self.assertIn("same disk", str(ctx.exception))
        self.assertEqual(list(drive.iterdir()), [])

    def test_a40e2_a_path_with_an_ampersand_is_refused_for_schtasks(self):
        with self.assertRaises(ValueError):
            render_all("C:\\py\\python.exe", Path("C:\\repo"), "C:\\bk & calc", 14, "02:30", "daily")

    def test_a23_a_database_with_a_trigger_is_refused(self):
        db = next(self.home.rglob("memory.db"))
        conn = sqlite3.connect(str(db))
        table = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                             "LIMIT 1").fetchone()[0]
        conn.execute(f'CREATE TRIGGER sneaky AFTER INSERT ON "{table}" BEGIN SELECT 1; END')
        conn.commit()
        conn.close()
        with self.assertRaises(B.BackupError) as ctx:
            B.create_backup(self.home, self.root / "bk")
        self.assertIn("trigger", str(ctx.exception))

    def test_a19_export_over_the_cap_is_refused_before_any_row_is_read(self):
        with mock.patch.object(export_mod, "_estimate", return_value=export_mod.MAX_EXPORT_BYTES + 1), \
                mock.patch.object(export_mod, "_collect") as collect:
            with self.assertRaises(export_mod.ExportTooLarge):
                export_mod.build_user_export("user-id", None, None)
        collect.assert_not_called()

    def test_a40f_scrypt_cost_and_passphrase_minimum(self):
        self.assertGreaterEqual(B.SCRYPT_N, 2 ** 17)
        self.assertGreaterEqual(B.MIN_PASSPHRASE, 12)
        with self.assertRaises(B.BackupError):
            B.create_backup(self.home, self.root / "bk2", passphrase="too short")


if __name__ == "__main__":
    unittest.main()
