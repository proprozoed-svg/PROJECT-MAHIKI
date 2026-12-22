"""Round 3: chunked encryption v2 (v1 still readable), key resets kept outside the backup (a35)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mahiki.backup as B
from mahiki.service import Service
from mahiki.users import _hash
from tests.backup_key import KEY, stop_test_key, use_test_key
from tests.test_backup import make_home
from mahiki.adapters import ScriptedModel
from tests.support import good_responder

REAL_LOAD_KEY = B.load_key  # setUpModule swaps it for a fixed test key
PW = "correct horse battery"


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False  # optional package; CI runs without it


@unittest.skipUnless(HAS_CRYPTO, "cryptography not installed (optional)")
class ChunkedEncryptionTests(unittest.TestCase):
    def test_round_trip_across_many_chunks(self):
        raw = bytes(range(256)) * 5000  # about 1.2 MB: two chunks at the real size
        out = bytearray()

        class Sink:
            def write(self, data):
                out.extend(data)

        B.encrypt_to(raw, Sink(), PW)
        self.assertTrue(bytes(out).startswith(B.MAGIC2))
        self.assertEqual(B.decrypt(bytes(out), PW), raw)

    def test_small_chunks_exercise_the_boundaries(self):
        raw = b"x" * 2500
        with mock.patch.object(B, "CHUNK", 1000):
            out = bytearray()

            class Sink:
                def write(self, data):
                    out.extend(data)

            B.encrypt_to(raw, Sink(), PW)
            blob = bytes(out)
            self.assertEqual(B.decrypt_v2(blob, PW), raw)
            # cut the final chunk off: refused, not silently shortened
            cut_at = len(blob) - 10
            with self.assertRaises(B.BackupError):
                B.decrypt_v2(blob[:cut_at], PW)
            # data added after the final chunk: refused
            with self.assertRaises(B.BackupError):
                B.decrypt_v2(blob + b"\x00" * 40, PW)

    def test_wrong_passphrase_is_refused(self):
        out = bytearray()

        class Sink:
            def write(self, data):
                out.extend(data)

        B.encrypt_to(b"hello", Sink(), PW)
        with self.assertRaises(B.BackupError):
            B.decrypt(bytes(out), "wrong passphrase here")

    def test_v1_backups_still_open(self):
        blob = B.encrypt(b"old format body", PW)  # the v1 writer, kept for reading
        self.assertTrue(blob.startswith(B.MAGIC))
        self.assertEqual(B.decrypt(blob, PW), b"old format body")

    def test_an_encrypted_backup_file_round_trips_through_create_and_restore(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        home = root / "data"
        make_home(home)
        archive = B.create_backup(home, root / "bk", passphrase=PW)
        self.assertTrue(archive.read_bytes().startswith(B.MAGIC2))
        self.assertIsNone(B.restore_backup(archive, root / "t", passphrase=PW))
        self.assertTrue((root / "t" / "users.db").exists())


class DoctorTests(unittest.TestCase):
    def test_doctor_warns_when_the_key_is_missing_and_writes_nothing(self):
        import os
        from mahiki import __main__ as cli
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(root / "cfg" / B.KEY_NAME),
                                          "MAHIKI_HOME": str(root / "data")}):
            with mock.patch("builtins.print") as printed, mock.patch.object(B, "load_key", REAL_LOAD_KEY):
                cli.main(["doctor"])
        text = " ".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertRegex(text, r"WARN\s+server key")
        self.assertFalse((root / "data").exists())
        self.assertFalse((root / "cfg").exists())

    def test_key_export_prints_the_key_for_a_recovery_copy(self):
        import os
        from mahiki import __main__ as cli
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        key = root / "cfg" / B.KEY_NAME
        with mock.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(key), "MAHIKI_HOME": str(root / "data")}):
            key.parent.mkdir(parents=True)
            key.write_bytes(bytes(range(32)))
            with mock.patch("builtins.print") as printed:
                self.assertEqual(cli.main(["backup", "key", "export"]), 0)
        self.assertIn(bytes(range(32)).hex(), [c.args[0] for c in printed.call_args_list if c.args])


class KeyResetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        import os
        from unittest import mock as m
        env = m.patch.dict(os.environ, {"MAHIKI_BACKUP_KEY": str(self.root / "config" / B.KEY_NAME)})
        env.start()
        self.addCleanup(env.stop)
        self.home = self.root / "data"
        self.svc = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        self.addCleanup(self.svc.close)
        self.old_key = self.svc.create_user("Asha")["key"]

    def _backup_then_reset(self):
        # backup dated 2023; the reset happens now, so it is newer than the backup
        archive = B.create_backup(self.home, self.root / "bk", clock=lambda: 1_700_000_000)
        self.svc.close()
        return archive

    def test_a_reset_after_the_backup_is_put_back_and_sessions_end(self):
        archive = self._backup_then_reset()
        # reset the key after the backup, with the same code path the admin command uses
        self.svc = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        self.addCleanup(self.svc.close)
        new_key = self.svc.reset_key("Asha")["key"]
        token = self.svc.login("Asha", new_key)["token"]
        self.svc.close()

        B.restore_backup(archive, self.home, overwrite=True)  # the old key is back in the backup

        fresh = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        self.addCleanup(fresh.close)
        self.assertIsNotNone(fresh.login("Asha", new_key)["token"])  # newest reset re-applied
        from mahiki.service import ApiError
        with self.assertRaises(ApiError):
            fresh.login("Asha", self.old_key)
        self.assertIsNone(fresh.user_for_token(token))  # the session from before the restore ended

    def test_resets_older_than_the_backup_are_not_reapplied(self):
        self.svc.close()
        self.svc = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        self.addCleanup(self.svc.close)
        self.svc.reset_key("Asha")  # reset recorded now (after 2023)
        self.svc.close()
        archive = B.create_backup(self.home, self.root / "bk2", clock=lambda: 4_102_444_800)  # 2100
        self.assertEqual(B.reapply_resets(self.root / "nothing", "2100-01-01T00:00:00Z"), 0)
        self.assertEqual(B.restore_backup(archive, self.root / "t2"), None)

    def test_the_reset_log_holds_hashes_not_keys(self):
        self.svc.close()
        self.svc = Service(self.home, ScriptedModel(good_responder), journal_key=KEY)
        self.addCleanup(self.svc.close)
        new_key = self.svc.reset_key("Asha")["key"]
        text = B.reset_log_path().read_text(encoding="utf-8")
        self.assertNotIn(new_key, text)
        self.assertIn(_hash(new_key), text)
        self.assertFalse(any(p.name == B.RESET_LOG for p in self.home.iterdir()))  # outside the data folder


if __name__ == "__main__":
    unittest.main()
