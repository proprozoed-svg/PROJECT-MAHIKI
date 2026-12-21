"""Fixes for bypasses the breaker found in the seven blockers (report: docs/review/backup_break_report.md
on claude/break-backup). Each test failed before its fix."""
import io
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mahiki import backup as B
from tests.test_backup import make_home

from tests.backup_key import stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


POSIX = os.name == "posix"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        make_home(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def user_dir(self) -> Path:
        return next((self.home / "users").iterdir())


class DeletedHeadTests(Base):
    def test_a_journal_with_lines_but_no_head_is_refused(self):
        (self.home / "auth.jsonl.head").unlink()
        with self.assertRaises(B.BackupError) as ctx:
            B.create_backup(self.home, self.root / "bk")
        self.assertIn("no head", str(ctx.exception))


class RetentionTests(Base):
    def test_empty_zips_dated_tomorrow_do_not_push_out_the_real_backup(self):
        dest = self.root / "bk"
        real = B.create_backup(self.home, dest)
        for i in range(3):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w"):
                pass
            (dest / f"mahiki-backup-{time.strftime('%Y%m%d', time.gmtime(time.time() + 86400))}-"
                    f"{i:02d}0000.zip").write_bytes(buf.getvalue())
        B.apply_retention(dest, 3)
        self.assertTrue(real.exists(), "the only real backup was deleted")

    def test_clock_set_back_never_deletes_the_backup_just_written(self):
        dest = self.root / "bk"
        B.create_backup(self.home, dest, clock=lambda: 1_800_100_000)  # a later-dated old backup
        newest = B.create_backup(self.home, dest, keep=1, clock=lambda: 1_800_000_000)  # clock went back
        self.assertTrue(newest.exists(), "the backup just written was deleted")


class PassphraseDowngradeTests(Base):
    def test_a_plain_zip_is_refused_when_a_passphrase_is_given(self):
        plain = B.create_backup(self.home, self.root / "bk")
        with self.assertRaises(B.BackupError):
            B.restore_backup(plain, self.root / "t", passphrase="correct horse")
        self.assertFalse(B.verify_backups(plain, "correct horse")[0][1])


class PartialCleanupTests(Base):
    def test_a_failed_write_leaves_no_partial_file(self):
        dest = self.root / "bk"
        with mock.patch.object(B, "_open_new_private", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(B.BackupError) as ctx:
                B.create_backup(self.home, dest)
        self.assertIn("nothing kept", str(ctx.exception))
        self.assertEqual([p for p in dest.iterdir() if p.name.endswith(".partial")], [])


class NonSqliteAndLinkTests(Base):
    def test_a_user_file_named_db_that_is_not_sqlite_does_not_break_backups(self):
        sandbox = self.user_dir() / "sandbox"
        sandbox.mkdir(exist_ok=True)
        (sandbox / "phone.db").write_bytes(b"not a database at all")
        archive = B.create_backup(self.home, self.root / "bk")
        restored = self.root / "r"
        B.restore_backup(archive, restored)
        self.assertEqual(next((restored / "users").iterdir()).joinpath("sandbox/phone.db").read_bytes(),
                         b"not a database at all")

    def test_symlinks_are_reported_not_silently_dropped(self):
        if not POSIX:
            self.skipTest("symlinks are POSIX-only here")
        os.symlink(self.root, self.home / "shortcut")
        notes: list[str] = []
        B.create_backup(self.home, self.root / "bk", report=notes)
        self.assertTrue(any("symlink" in n and "shortcut" in n for n in notes), notes)

    def test_a_hard_link_to_a_file_outside_is_not_copied_in(self):
        if not POSIX:
            self.skipTest("hard links checked on POSIX")
        outside = self.root / "outside.txt"
        outside.write_text("outside secret")
        os.link(outside, self.home / "linked.txt")
        notes: list[str] = []
        archive = B.create_backup(self.home, self.root / "bk", report=notes)
        with zipfile.ZipFile(archive) as zf:
            self.assertFalse(any(n.endswith("linked.txt") for n in zf.namelist()))
            self.assertFalse(any(b"outside secret" in zf.read(n) for n in zf.namelist()))
        self.assertTrue(any("hard link" in n for n in notes), notes)


class DamagedArchiveTests(unittest.TestCase):
    def test_garbage_is_a_backup_error_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(B.BackupError):
                B._extract(b"PK\x03\x04" + b"\x00" * 40, Path(tmp) / "w")

    def test_a_flipped_byte_in_a_compressed_member_is_a_backup_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps({"format": "mahiki-backup", "version": 1,
                                                         "files": {"a.txt": {"sha256": "0" * 64, "bytes": 5}}}))
                zf.writestr("data/a.txt", "hello " * 200)
            raw = bytearray(buf.getvalue())
            raw[len(raw) // 2] ^= 0xFF  # corrupt the compressed data
            with self.assertRaises(B.BackupError):
                B._extract(bytes(raw), Path(tmp) / "w")


if __name__ == "__main__":
    unittest.main()
