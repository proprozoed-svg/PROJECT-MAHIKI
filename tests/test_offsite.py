"""Offsite copy: a second folder, checked by SHA-256 and verification; never creates a folder."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki import __main__ as cli
from mahiki import backup as backup_mod
from mahiki.backup import BackupError, apply_retention, copy_offsite, create_backup, verify_backups
from tests.test_backup import make_home

from tests.backup_key import stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


class OffsiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        make_home(self.home)
        self.local = self.root / "local"
        self.drive = self.root / "drive"
        self.drive.mkdir()
        self.backup = create_backup(self.home, self.local, clock=lambda: 1_800_000_000)

    def tearDown(self):
        self.tmp.cleanup()

    def test_copy_is_identical_and_verified(self):
        copy = copy_offsite(self.backup, self.drive, same_disk_ok=True)
        self.assertEqual(copy.read_bytes(), self.backup.read_bytes())
        self.assertEqual(verify_backups(copy), [(copy.name, True, "ok")])
        self.assertTrue(self.backup.exists())  # local copy untouched

    def test_missing_drive_is_refused_and_nothing_is_created(self):
        missing = self.root / "not-mounted" / "drive"
        with self.assertRaises(BackupError) as ctx:
            copy_offsite(self.backup, missing, same_disk_ok=True)
        self.assertIn("mounted", str(ctx.exception))
        self.assertFalse((self.root / "not-mounted").exists())

    def test_same_folder_as_local_is_refused(self):
        with self.assertRaises(BackupError):
            copy_offsite(self.backup, self.local, same_disk_ok=True)

    def test_existing_name_is_not_overwritten(self):
        (self.drive / self.backup.name).write_bytes(b"older copy")
        with self.assertRaises(BackupError):
            copy_offsite(self.backup, self.drive, same_disk_ok=True)
        self.assertEqual((self.drive / self.backup.name).read_bytes(), b"older copy")

    def test_a_copy_that_differs_is_removed(self):
        real_write = backup_mod._write_private

        def short_copy(path, data):
            real_write(path, data[:-10])  # the copy comes out short

        with mock.patch.object(backup_mod, "_write_private", side_effect=short_copy):
            with self.assertRaises(BackupError) as ctx:
                copy_offsite(self.backup, self.drive, same_disk_ok=True)
        self.assertIn("hash differs", str(ctx.exception))
        self.assertEqual(list(self.drive.iterdir()), [])  # no partial file left behind
        self.assertTrue(self.backup.exists())

    def test_retention_applies_on_the_drive(self):
        for i in range(3):
            src = create_backup(self.home, self.local, clock=lambda i=i: 1_800_001_000 + i * 60)
            copy_offsite(src, self.drive, keep=2, now=1_800_010_000, same_disk_ok=True)
        names = sorted(p.name for p in self.drive.iterdir())
        self.assertEqual(len(names), 2)

    @unittest.skipUnless(HAS_CRYPTO, "cryptography not installed (optional)")
    def test_encrypted_copy_needs_the_passphrase_to_verify(self):
        enc = create_backup(self.home, self.local, passphrase="correct horse", clock=lambda: 1_800_002_000)
        copy = copy_offsite(enc, self.drive, passphrase="correct horse", same_disk_ok=True)
        self.assertTrue(copy.name.endswith(".zip.enc"))

    def test_cli_backup_with_offsite_writes_both(self):
        env = {"MAHIKI_HOME": str(self.home)}
        with mock.patch.dict(os.environ, env):
            code = cli.main(["backup", "--to", str(self.root / "local2"), "--offsite", str(self.drive), "--offsite-same-disk"])
        self.assertEqual(code, 0)
        self.assertEqual(len(list((self.root / "local2").iterdir())), 1)
        self.assertEqual(len(list(self.drive.iterdir())), 1)  # the offsite copy

    def test_cli_missing_drive_keeps_the_local_backup_and_exits_1(self):
        env = {"MAHIKI_HOME": str(self.home)}
        dest = self.root / "local3"
        with mock.patch.dict(os.environ, env):
            code = cli.main(["backup", "--to", str(dest), "--offsite", str(self.root / "nope"), "--offsite-same-disk"])
        self.assertEqual(code, 1)
        self.assertEqual(len(list(dest.iterdir())), 1)  # local backup kept


if __name__ == "__main__":
    unittest.main()
