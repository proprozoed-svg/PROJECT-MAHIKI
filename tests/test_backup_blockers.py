"""Release blockers from the advisor review (docs/review/backup_attack_plan.md). Each test failed
before its fix. POSIX-only checks are skipped on Windows."""
import io
import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from mahiki import backup as B
from mahiki.journal import Journal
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


class AuditLogTests(Base):
    def test_backup_succeeds_with_a_real_audit_log(self):
        # The gateway's audit.jsonl has no hash-chain "seq". It must back up like any other file.
        (self.user_dir() / "audit.jsonl").write_text(json.dumps({"ts": 1, "tool": "fs.write"}) + "\n")
        archive = B.create_backup(self.home, self.root / "bk")
        restored = self.root / "restored"
        B.restore_backup(archive, restored)
        self.assertTrue((next((restored / "users").iterdir()) / "audit.jsonl").is_file())

    def test_a_non_utf8_journal_is_a_backup_error_not_a_crash(self):
        (self.user_dir() / "journal.jsonl").write_bytes(b"\xff\xfe not text\n")
        with self.assertRaises(B.BackupError):
            B.create_backup(self.home, self.root / "bk")


class JournalLaunderingTests(Base):
    def test_a_truncated_live_journal_is_refused_not_blessed(self):
        journal = Journal(self.home / "auth.jsonl")
        for _ in range(3):
            journal.append("x", "login_ok")
        lines = (self.home / "auth.jsonl").read_text().splitlines(True)
        (self.home / "auth.jsonl").write_text("".join(lines[:-2]))  # tail removed; the live head says more
        with self.assertRaises(B.BackupError) as ctx:
            B.create_backup(self.home, self.root / "bk")
        self.assertIn("auth.jsonl", str(ctx.exception))
        self.assertFalse((self.root / "bk").exists() and any((self.root / "bk").iterdir()))


class DowngradeTests(Base):
    def test_a_plain_zip_named_encrypted_is_refused_even_with_a_passphrase(self):
        plain = B.create_backup(self.home, self.root / "bk", clock=lambda: 1_800_000_000)
        fake = plain.with_name(plain.name[:-4] + ".zip.enc")  # ".zip" becomes ".zip.enc"
        os.rename(plain, fake)
        results = B.verify_backups(fake, "correct horse")
        self.assertFalse(results[0][1], "a plain zip must not pass as encrypted")
        with self.assertRaises(B.BackupError):
            B.restore_backup(fake, self.root / "t", passphrase="correct horse")


@unittest.skipUnless(POSIX, "file modes are POSIX-only")
class PermissionTests(Base):
    def setUp(self):
        super().setUp()
        previous = os.umask(0o022)  # the advisor's setting: a typical shared machine
        self.addCleanup(os.umask, previous)

    def test_backup_file_is_0600_and_folder_0700(self):
        dest = self.root / "bk"
        archive = B.create_backup(self.home, dest)
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o700)

    def test_restored_files_are_private(self):
        archive = B.create_backup(self.home, self.root / "bk")
        target = self.root / "restored"
        B.restore_backup(archive, target)
        self.assertEqual(stat.S_IMODE((target / "auth.jsonl").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)


@unittest.skipUnless(POSIX, "symlinks are POSIX-only here")
class SymlinkTests(Base):
    def test_a_planted_partial_symlink_cannot_redirect_the_write(self):
        dest = self.root / "bk"
        dest.mkdir()
        victim = self.root / "victim.txt"
        victim.write_text("precious")
        stamp = "19700101-001640"  # clock 1000 seconds
        os.symlink(victim, dest / f".mahiki-backup-{stamp}.zip.partial")
        B.create_backup(self.home, dest, clock=lambda: 1000)
        self.assertEqual(victim.read_bytes(), b"precious")

    def test_a_planted_partial_symlink_in_the_offsite_folder_is_not_followed(self):
        local = self.root / "local"
        archive = B.create_backup(self.home, local, clock=lambda: 1000)
        drive = self.root / "drive"
        drive.mkdir()
        victim = self.root / "victim2.txt"
        victim.write_text("precious")
        os.symlink(victim, drive / f".{archive.name}.partial")
        B.copy_offsite(archive, drive, same_disk_ok=True)
        self.assertEqual(victim.read_bytes(), b"precious")


class RetentionTests(Base):
    def test_junk_with_future_dates_does_not_delete_the_real_backup(self):
        dest = self.root / "bk"
        real = B.create_backup(self.home, dest)  # made now
        for i in range(3):
            (dest / f"mahiki-backup-2999010{i}-000000.zip").write_bytes(b"junk")
        B.apply_retention(dest, 3)
        self.assertTrue(real.exists(), "the only real backup was deleted")


class DestinationTests(Base):
    def test_a_backup_into_the_data_folder_is_refused(self):
        with self.assertRaises(B.BackupError):
            B.create_backup(self.home, self.home)
        with self.assertRaises(B.BackupError):
            B.create_backup(self.home, self.home / "bk")

    def test_an_archive_with_no_files_is_not_a_verified_backup(self):
        raw = _zip({"manifest.json": json.dumps({"format": "mahiki-backup", "version": 1, "files": {}})})
        with self.assertRaises(B.BackupError):
            B._extract(raw, self.root / "empty-check")


def _zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


if __name__ == "__main__":
    unittest.main()
