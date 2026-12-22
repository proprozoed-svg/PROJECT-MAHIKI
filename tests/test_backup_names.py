"""Advisor probe items 6-8: member names refused on every OS, file-then-folder collisions refused
cleanly, and member count checked before anything is written."""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from mahiki import backup as B

from tests.backup_key import signed, stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()



def _zip(names_bodies: list[tuple[str, bytes]], manifest_files: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", signed(
            {"format": "mahiki-backup", "version": 1, "files": manifest_files or {}}))
        for name, body in names_bodies:
            zf.writestr(name, body)
    return buf.getvalue()


class NameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def assert_refused(self, name: str):
        out = self.root / "w"
        with self.assertRaises(B.BackupError, msg=name):
            B._extract(_zip([(name, b"x")]), out)
        self.assertFalse((out / "data").exists(), f"something was written for {name!r}")

    def test_colon_names_are_refused_on_every_os(self):
        for name in ("data/x.db:evil", "data/a:b/c.txt", "data/C:evil.txt"):
            self.assert_refused(name)

    def test_reserved_windows_names_are_refused_on_every_os(self):
        for name in ("data/CON", "data/nul.txt", "data/com1", "data/LPT9.log", "data/aux/x", "data/Prn.db"):
            self.assert_refused(name)

    def test_trailing_dot_or_space_is_refused_on_every_os(self):
        for name in ("data/a. ", "data/b.", "data/dir /x", "data/c. /d.txt"):
            self.assert_refused(name)

    def test_ordinary_names_still_pass(self):
        self.assertTrue(B.safe_rel("users/abc/memory.db"))
        self.assertTrue(B.safe_rel("users/abc/journal.jsonl.head"))

    def test_manifest_keys_with_a_colon_are_refused(self):
        out = self.root / "m"
        raw = _zip([], {"x:evil": {"sha256": "0" * 64, "bytes": 1}})
        with self.assertRaises(B.BackupError) as ctx:
            B._extract(raw, out)
        self.assertIn("unsafe path in manifest", str(ctx.exception))


class CollisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_file_then_folder_with_the_same_name_is_a_clean_refusal(self):
        out = self.root / "c"
        raw = _zip([("data/a", b"1"), ("data/a/b", b"2")])
        with self.assertRaises(B.BackupError) as ctx:
            B._extract(raw, out)  # not FileExistsError
        self.assertIn("collide", str(ctx.exception))
        self.assertFalse((out / "data").exists())

    def test_a_folder_entry_then_a_file_of_the_same_name_is_a_clean_refusal(self):
        out = self.root / "c3"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"format": "mahiki-backup", "version": 1, "files": {}}))
            zf.writestr("data/a/", b"")
            zf.writestr("data/a", b"1")
        with self.assertRaises(B.BackupError) as ctx:
            B._extract(buf.getvalue(), out)
        self.assertIn("collide", str(ctx.exception))

    def test_folder_then_file_with_the_same_name_is_a_clean_refusal(self):
        out = self.root / "c2"
        raw = _zip([("data/a/b", b"2"), ("data/a", b"1")])
        with self.assertRaises(B.BackupError):
            B._extract(raw, out)


class CountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_too_many_members_is_refused_before_any_is_written(self):
        members = [(f"data/{i}", b"") for i in range(B.MAX_MEMBERS + 5)]
        out = self.root / "many"
        with self.assertRaises(B.BackupError) as ctx:
            B._extract(_zip(members), out)
        self.assertIn("too many", str(ctx.exception))
        self.assertFalse((out / "data").exists())  # nothing written at all

    def test_the_count_limit_is_a_module_constant(self):
        self.assertGreaterEqual(B.MAX_MEMBERS, 1000)


if __name__ == "__main__":
    unittest.main()
