"""Backup, verify and restore: consistent copies under writes, tamper detection, restore never overwrites
by default, retention, optional encryption, and the command line."""
import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mahiki import __main__ as cli
from mahiki.adapters import ScriptedModel
from mahiki.backup import (
    BackupError, RestoreRefused, apply_retention, create_backup, restore_backup,
)
from mahiki.service import ApiError, Service
from tests.support import good_responder

from tests.backup_key import KEY, signed, stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


def make_home(folder: Path):
    """A small real data folder: one user with a conversation and a memory fact. Returns the user key."""
    svc = Service(folder, ScriptedModel(good_responder), journal_key=KEY)
    try:
        made = svc.create_user("Asha")
        user = svc.users.get(made["user"]["id"])
        cid = svc.new_conversation(user)["id"]
        svc.chat(user, "remember the blue door", conversation=cid)
        with svc.workspaces.locked(user.id) as ws:
            entry = ws.memory.write("blue door fact", source="test", author="user")
            ws.memory.accept(entry.id)
        return made["key"]
    finally:
        svc.close()


def rewrite_zip(path: Path, change) -> None:
    """Rewrite a backup zip, letting `change(name, body) -> body` alter each member."""
    with zipfile.ZipFile(path) as zf:
        members = [(i.filename, zf.read(i)) for i in zf.infolist()]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, body in members:
            zf.writestr(name, change(name, body))
    path.write_bytes(buf.getvalue())


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.key = make_home(self.home)
        self.dest = self.root / "backups"

    def tearDown(self):
        self.tmp.cleanup()

    def _restored_home_has_user(self, home: Path) -> bool:
        svc = Service(home, ScriptedModel(good_responder), journal_key=KEY)
        try:
            session = svc.login("Asha", self.key)  # the restored key still works
            return session["user"]["name"] == "Asha"
        finally:
            svc.close()

    def test_backup_restores_to_a_working_folder(self):
        archive = create_backup(self.home, self.dest)
        self.assertTrue(archive.name.endswith(".zip"))
        target = self.root / "restored"
        self.assertIsNone(restore_backup(archive, target))
        self.assertTrue(self._restored_home_has_user(target))

    def test_consistent_while_the_server_writes(self):
        svc = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        user = svc.users.get(svc.login("Asha", self.key)["user"]["id"])
        stop = threading.Event()

        def writer():
            while not stop.is_set():
                try:
                    cid = svc.new_conversation(user)["id"]
                    svc.chat(user, "another note", conversation=cid)
                except ApiError:
                    return
        thread = threading.Thread(target=writer)
        thread.start()
        try:
            for _ in range(2):
                archive = create_backup(self.home, self.dest, clock=lambda: 1_800_000_000 + _)
                self.assertTrue(archive.is_file())  # create_backup verifies every database before keeping it
        finally:
            stop.set()
            thread.join()
            svc.close()
        target = self.root / "after-writes"
        restore_backup(self.dest / sorted(os.listdir(self.dest))[0], target)
        self.assertTrue(self._restored_home_has_user(target))

    def test_tampered_database_is_detected(self):
        archive = create_backup(self.home, self.dest)
        with zipfile.ZipFile(archive) as zf:
            self.assertTrue(any(n.endswith("/memory.db") for n in zf.namelist()))

        def change(name, body):
            if name.startswith("data/users/") and name.endswith("/memory.db"):
                return body[:-1] + bytes([body[-1] ^ 0xFF])
            return body
        rewrite_zip(archive, change)
        with self.assertRaises(BackupError) as ctx:
            restore_backup(archive, self.root / "t1")
        self.assertIn("changed since the backup", str(ctx.exception))
        self.assertFalse((self.root / "t1").exists())

    def test_tampered_journal_is_detected_even_with_a_fixed_manifest(self):
        archive = create_backup(self.home, self.dest)

        # Edit a journal line, then give the manifest the new hash, so only the hash chain can catch it.
        with zipfile.ZipFile(archive) as zf:
            members = {i.filename: zf.read(i) for i in zf.infolist()}
        manifest = json.loads(members["manifest.json"])
        target = next(rel for rel in manifest["files"] if rel.endswith("journal.jsonl"))
        lines = members["data/" + target].decode().splitlines()
        lines[0] = lines[0].replace('"who"', '"WHO"', 1)
        new_body = ("\n".join(lines) + "\n").encode()
        members["data/" + target] = new_body
        manifest["files"][target] = {"sha256": hashlib.sha256(new_body).hexdigest(), "bytes": len(new_body)}
        members["manifest.json"] = signed(manifest)  # the forger has the new hash, but not the server key
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, body in members.items():
                zf.writestr(name, body)
        archive.write_bytes(buf.getvalue())
        with self.assertRaises(BackupError) as ctx:
            restore_backup(archive, self.root / "t2")
        self.assertIn("hash chain", str(ctx.exception))

    def test_restore_refuses_to_overwrite_without_the_flag(self):
        archive = create_backup(self.home, self.dest)
        existing = self.root / "existing"
        existing.mkdir()
        (existing / "keep.txt").write_text("my data")
        with self.assertRaises(RestoreRefused):
            restore_backup(archive, existing)
        self.assertEqual((existing / "keep.txt").read_text(), "my data")  # untouched

    def test_restore_with_overwrite_moves_the_old_folder_aside(self):
        archive = create_backup(self.home, self.dest)
        existing = self.root / "existing"
        existing.mkdir()
        (existing / "keep.txt").write_text("my data")
        aside = restore_backup(archive, existing, overwrite=True, clock=lambda: 1_800_000_000)
        self.assertIsNotNone(aside)
        self.assertEqual((aside / "keep.txt").read_text(), "my data")  # moved, not deleted
        self.assertTrue(self._restored_home_has_user(existing))

    def test_restore_into_an_empty_folder_needs_no_flag(self):
        archive = create_backup(self.home, self.dest)
        empty = self.root / "empty"
        empty.mkdir()
        self.assertIsNone(restore_backup(archive, empty))
        self.assertTrue(self._restored_home_has_user(empty))

    def test_path_traversal_in_archive_is_refused(self):
        archive = create_backup(self.home, self.dest)
        rewrite_zip(archive, lambda name, body: body)
        with zipfile.ZipFile(archive, "a") as zf:
            zf.writestr("data/../../evil.txt", "x")
        with self.assertRaises(BackupError):
            restore_backup(archive, self.root / "t3")
        self.assertFalse((self.root / "evil.txt").exists())

    def test_retention_keeps_the_newest_and_leaves_other_files(self):
        for i in range(4):
            create_backup(self.home, self.dest, clock=lambda i=i: 1_800_000_000 + i * 60)
        (self.dest / "notes.txt").write_text("not a backup")
        deleted = apply_retention(self.dest, 2, now=1_800_001_000)
        self.assertEqual(len(deleted), 2)
        kept = sorted(p.name for p in self.dest.iterdir() if p.name.startswith("mahiki-backup-"))
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[-1], sorted(p.name for p in self.dest.iterdir() if p.name.startswith("mahiki-"))[-1])
        self.assertTrue((self.dest / "notes.txt").exists())

    def test_empty_home_is_refused(self):
        with self.assertRaises(BackupError):
            create_backup(self.root / "nothing", self.dest)

    @unittest.skipUnless(HAS_CRYPTO, "cryptography not installed (optional)")
    def test_encrypted_backup_round_trip_and_wrong_passphrase(self):
        archive = create_backup(self.home, self.dest, passphrase="correct horse")
        self.assertTrue(archive.name.endswith(".zip.enc"))
        self.assertNotIn(b"PK\x03\x04", archive.read_bytes()[:64])  # not a plain zip on disk
        target = self.root / "enc"
        restore_backup(archive, target, passphrase="correct horse")
        self.assertTrue(self._restored_home_has_user(target))
        with self.assertRaises(BackupError):
            restore_backup(archive, self.root / "enc2", passphrase="wrong passphrase")
        with self.assertRaises(BackupError):
            restore_backup(archive, self.root / "enc3")  # no passphrase given

    @unittest.skipUnless(HAS_CRYPTO, "cryptography not installed (optional)")
    def test_encrypted_backup_detects_tampering(self):
        archive = create_backup(self.home, self.dest, passphrase="correct horse")
        blob = bytearray(archive.read_bytes())
        blob[-5] ^= 0x01
        archive.write_bytes(bytes(blob))
        with self.assertRaises(BackupError):
            restore_backup(archive, self.root / "enc4", passphrase="correct horse")

    def test_short_passphrase_is_refused(self):
        with self.assertRaises(BackupError):
            create_backup(self.home, self.dest, passphrase="short")

    def test_missing_cryptography_gives_a_clear_message(self):
        with mock.patch("mahiki.backup._aesgcm", side_effect=BackupError("needs cryptography")):
            with self.assertRaises(BackupError) as ctx:
                create_backup(self.home, self.dest, passphrase="long enough phrase")
        self.assertIn("cryptography", str(ctx.exception))


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        make_home(self.home)
        self.env = mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_backup_then_restore_refuses_then_overwrites(self):
        dest = self.root / "bk"
        self.assertEqual(cli.main(["backup", "--to", str(dest)]), 0)
        archive = next(dest.iterdir())
        self.assertEqual(cli.main(["restore", str(archive)]), 2)  # home has data: refused
        self.assertEqual(cli.main(["restore", str(archive), "--overwrite"]), 0)
        self.assertTrue((self.home / "users.db").is_file())

    def test_restore_into_a_missing_home_creates_no_stray_files(self):
        dest = self.root / "bk"
        cli.main(["backup", "--to", str(dest)])
        fresh = self.root / "fresh-home"
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(fresh)}):
            self.assertEqual(cli.main(["restore", str(next(dest.iterdir()))]), 0)
        self.assertTrue((fresh / "users.db").is_file())

    def test_restore_of_a_damaged_file_exits_with_an_error(self):
        dest = self.root / "bk"
        cli.main(["backup", "--to", str(dest)])
        archive = next(dest.iterdir())
        archive.write_bytes(b"not a zip at all")
        self.assertEqual(cli.main(["restore", str(archive), "--overwrite"]), 1)

    def test_backup_keep_option_applies_retention(self):
        dest = self.root / "bk"
        for _ in range(3):
            cli.main(["backup", "--to", str(dest), "--keep", "1"])
        self.assertEqual(len([p for p in dest.iterdir() if p.name.startswith("mahiki-backup-")]), 1)


if __name__ == "__main__":
    unittest.main()
