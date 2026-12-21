"""The server signing key: real key file, never in a backup, required to check or restore."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

import mahiki.backup as B
from tests.test_backup import make_home


class ServerKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        make_home(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_backup_makes_a_private_key_outside_the_archive(self):
        archive = B.create_backup(self.home, self.root / "bk")
        key_file = self.home / B.KEY_NAME
        self.assertEqual(len(key_file.read_bytes()), 32)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            self.assertFalse(any(B.KEY_NAME in n for n in zf.namelist()))

    def test_restore_writes_the_same_key_back(self):
        archive = B.create_backup(self.home, self.root / "bk")
        key = (self.home / B.KEY_NAME).read_bytes()
        target = self.root / "fresh"
        B.restore_backup(archive, target, key=key)
        self.assertEqual((target / B.KEY_NAME).read_bytes(), key)

    def test_restore_into_a_fresh_folder_needs_the_key(self):
        archive = B.create_backup(self.home, self.root / "bk")
        with self.assertRaises(B.BackupError) as ctx:
            B.restore_backup(archive, self.root / "fresh")
        self.assertIn("server key", str(ctx.exception))
        self.assertFalse((self.root / "fresh").exists())

    def test_backup_signed_by_another_server_is_refused(self):
        archive = B.create_backup(self.home, self.root / "bk")
        with self.assertRaises(B.BackupError) as ctx:
            B.restore_backup(archive, self.root / "t", key=bytes(range(1, 33)))
        self.assertIn("not signed by this server's key", str(ctx.exception))
        self.assertFalse((self.root / "t").exists())
        results = B.verify_backups(archive.parent, key=bytes(range(1, 33)))
        self.assertFalse(results[0][1])

    def test_forged_manifest_without_the_key_is_refused(self):
        archive = B.create_backup(self.home, self.root / "bk")
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            members = {i.filename: zf.read(i) for i in zf.infolist()}
        manifest = json.loads(members["manifest.json"])
        manifest["version"] = 1
        manifest["mac"] = "0" * 64  # a forger cannot compute the real one
        members["manifest.json"] = json.dumps(manifest).encode()
        with zipfile.ZipFile(archive, "w") as zf:
            for name, body in members.items():
                zf.writestr(name, body)
        with self.assertRaises(B.BackupError) as ctx:
            B.restore_backup(archive, self.root / "t", key=(self.home / B.KEY_NAME).read_bytes())
        self.assertIn("not signed by this server's key", str(ctx.exception))

    def test_a_key_file_of_the_wrong_size_is_refused(self):
        (self.home / B.KEY_NAME).write_bytes(b"short")
        with self.assertRaises(B.BackupError) as ctx:
            B.create_backup(self.home, self.root / "bk")
        self.assertIn("32-byte key", str(ctx.exception))

    def test_an_existing_key_is_reused(self):
        B.create_backup(self.home, self.root / "bk1", clock=lambda: 1_800_000_000)
        first = (self.home / B.KEY_NAME).read_bytes()
        archive = B.create_backup(self.home, self.root / "bk2", clock=lambda: 1_800_000_100)
        self.assertEqual((self.home / B.KEY_NAME).read_bytes(), first)
        self.assertIsNone(B.restore_backup(archive, self.root / "t", key=first))


class ServerKeyCliTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        self.mock = mock
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        make_home(self.home)
        self.archive = B.create_backup(self.home, self.root / "bk")
        self.key_file = self.root / "server.key"
        self.key_file.write_bytes((self.home / B.KEY_NAME).read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_restore_into_a_fresh_home_with_key_file(self):
        from mahiki import __main__ as cli
        fresh = self.root / "fresh"
        with self.mock.patch.dict(os.environ, {"MAHIKI_HOME": str(fresh)}):
            self.assertEqual(cli.main(["restore", str(self.archive), "--key-file", str(self.key_file)]), 0)
            self.assertEqual(cli.main(["restore", str(self.archive)]), 2)  # data is there: needs --overwrite
        self.assertEqual((fresh / B.KEY_NAME).read_bytes(), self.key_file.read_bytes())

    def test_verify_with_wrong_key_file_fails(self):
        from mahiki import __main__ as cli
        wrong = self.root / "wrong.key"
        wrong.write_bytes(bytes(range(1, 33)))
        with self.mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
            self.assertEqual(cli.main(["backup", "verify", str(self.archive), "--key-file", str(wrong)]), 1)
            self.assertEqual(cli.main(["backup", "verify", str(self.archive), "--key-file", str(self.key_file)]), 0)


if __name__ == "__main__":
    unittest.main()
