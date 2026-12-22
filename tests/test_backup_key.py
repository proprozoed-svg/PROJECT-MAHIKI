"""The server signing key: real key file, never in a backup, required to check or restore."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mahiki.backup as B
from tests.backup_key import KEY
from tests.test_backup import make_home


class ServerKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        self.keyfile = self.root / "config" / "mahiki" / B.KEY_NAME  # stands in for the OS config folder
        env = mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(self.keyfile)})
        env.start()
        self.addCleanup(env.stop)
        self.keyfile.parent.mkdir(parents=True)
        self.keyfile.write_bytes(KEY)  # the server key the journal heads are signed with
        make_home(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_backup_makes_a_private_key_outside_the_data_folder_and_the_archive(self):
        archive = B.create_backup(self.home, self.root / "bk")
        self.assertEqual(len(self.keyfile.read_bytes()), 32)
        self.assertFalse((self.home / B.KEY_NAME).exists())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.keyfile.stat().st_mode), 0o600)
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            self.assertFalse(any(B.KEY_NAME in n for n in zf.namelist()))

    def test_restore_into_a_fresh_folder_needs_the_key(self):
        archive = B.create_backup(self.home, self.root / "bk")
        self.keyfile.unlink()
        with self.assertRaises(B.BackupError) as ctx:
            B.restore_backup(archive, self.root / "fresh")
        self.assertIn("server key", str(ctx.exception))
        self.assertFalse((self.root / "fresh").exists())

    def test_default_key_location_is_not_the_data_folder(self):
        with mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": ""}):
            self.assertNotEqual(B.key_path().parent, self.home)
            self.assertEqual(B.key_path().name, B.KEY_NAME)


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
            B.restore_backup(archive, self.root / "t", key=self.keyfile.read_bytes())
        self.assertIn("not signed by this server's key", str(ctx.exception))

    def test_a_key_file_of_the_wrong_size_is_refused(self):
        self.keyfile.parent.mkdir(parents=True, exist_ok=True)
        self.keyfile.write_bytes(b"short")
        with self.assertRaises(B.BackupError) as ctx:
            B.create_backup(self.home, self.root / "bk")
        self.assertIn("32-byte key", str(ctx.exception))

    def test_an_existing_key_is_reused(self):
        B.create_backup(self.home, self.root / "bk1", clock=lambda: 1_800_000_000)
        first = self.keyfile.read_bytes()
        archive = B.create_backup(self.home, self.root / "bk2", clock=lambda: 1_800_000_100)
        self.assertEqual(self.keyfile.read_bytes(), first)
        self.assertIsNone(B.restore_backup(archive, self.root / "t", key=first))


class ServerKeyCliTests(unittest.TestCase):
    def setUp(self):
        self.mock = mock
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "data"
        make_home(self.home)
        self.keyfile = self.root / "config" / B.KEY_NAME
        env = mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(self.keyfile)})
        env.start()
        self.addCleanup(env.stop)
        self.keyfile.parent.mkdir(parents=True)
        self.keyfile.write_bytes(KEY)
        self.archive = B.create_backup(self.home, self.root / "bk")
        self.key_file = self.root / "server.key"
        self.key_file.write_bytes(self.keyfile.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_restore_into_a_fresh_home_with_key_file(self):
        from mahiki import __main__ as cli
        fresh = self.root / "fresh"
        with self.mock.patch.dict(os.environ, {"MAHIKI_HOME": str(fresh)}):
            self.assertEqual(cli.main(["restore", str(self.archive), "--key-file", str(self.key_file)]), 0)
            self.assertEqual(cli.main(["restore", str(self.archive)]), 2)  # data is there: needs --overwrite
        self.assertFalse((fresh / B.KEY_NAME).exists())  # the key is never written into a data folder

    def test_verify_with_wrong_key_file_fails(self):
        from mahiki import __main__ as cli
        wrong = self.root / "wrong.key"
        wrong.write_bytes(bytes(range(1, 33)))
        with self.mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
            self.assertEqual(cli.main(["backup", "verify", str(self.archive), "--key-file", str(wrong)]), 1)
            self.assertEqual(cli.main(["backup", "verify", str(self.archive), "--key-file", str(self.key_file)]), 0)


if __name__ == "__main__":
    unittest.main()
