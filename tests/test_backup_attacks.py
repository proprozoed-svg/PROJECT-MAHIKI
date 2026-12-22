"""Attacks on our own backup and export: zip-slip, symlinks, duplicate names, tampered manifests,
zip bombs, and one user reaching another user's data."""
import hashlib
import http.client
import io
import json
import os
import stat
import tempfile
import threading
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path
from unittest import mock

from mahiki import __main__ as cli
from mahiki import backup as backup_mod
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.backup import BackupError, create_backup, restore_backup
from mahiki.service import Service
from tests.support import good_responder
from tests.test_backup import make_home

from tests.backup_key import KEY, signed, stop_test_key, use_test_key
from tests.support import device_headers


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()


BOB_NOTE = "bob quiet orchard note"


def _zip_of(members: list[tuple[str, bytes, int | None]]) -> bytes:
    """Build a zip from (name, body, unix mode or None). Names are written as given, so attacks survive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, body, mode in members:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, body)
    return buf.getvalue()


def _manifest_for(files: dict[str, bytes]) -> bytes:
    entries = {rel: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)} for rel, b in files.items()}
    return json.dumps({"format": "mahiki-backup", "version": 1, "files": entries}).encode()


class ZipSlipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "work"
        self.root.mkdir()
        self.outside = Path(self.tmp.name) / "outside.txt"

    def tearDown(self):
        self.tmp.cleanup()

    def _attempt(self, raw: bytes):
        with self.assertRaises(BackupError):
            backup_mod._extract(raw, self.root)
        self.assertFalse(self.outside.exists())
        self.assertEqual([p for p in self.root.rglob("*") if p.is_file()], [])  # nothing written

    def test_absolute_path_refused(self):
        self._attempt(_zip_of([("manifest.json", b"{}", None), (str(self.outside), b"x", None)]))

    def test_dotdot_path_refused(self):
        self._attempt(_zip_of([("manifest.json", b"{}", None), ("data/../../outside.txt", b"x", None)]))

    def test_backslash_path_refused(self):
        self._attempt(_zip_of([("manifest.json", b"{}", None), ("data\\..\\..\\outside.txt", b"x", None)]))

    def test_drive_letter_refused(self):
        self._attempt(_zip_of([("manifest.json", b"{}", None), ("C:outside.txt", b"x", None)]))

    def test_symlink_member_refused(self):
        link_mode = stat.S_IFLNK | 0o777
        self._attempt(_zip_of([
            ("manifest.json", b"{}", None),
            ("data/link", str(self.outside).encode(), link_mode),
        ]))

    def test_duplicate_names_refused(self):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)  # zipfile warns about the duplicate we build on purpose
            raw = _zip_of([
                ("manifest.json", b"{}", None),
                ("data/a.txt", b"one", None),
                ("data/a.txt", b"two", None),
            ])
        self._attempt(raw)

    def test_member_outside_data_refused(self):
        self._attempt(_zip_of([("manifest.json", b"{}", None), ("other/x.txt", b"x", None)]))


class TamperedManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.body = b"hello"

    def tearDown(self):
        self.tmp.cleanup()

    def _with_manifest(self, manifest: dict, files: dict[str, bytes]):
        members = [("manifest.json", signed(manifest), None)]
        members += [(f"data/{rel}", body, None) for rel, body in files.items()]
        return _zip_of(members)

    def test_unsafe_path_in_manifest_refused(self):
        files = {"a.txt": self.body}
        manifest = json.loads(_manifest_for(files))
        manifest["files"]["../../evil.txt"] = {"sha256": hashlib.sha256(self.body).hexdigest(), "bytes": 5}
        outside = self.root / "evil.txt"
        with self.assertRaises(BackupError) as ctx:
            backup_mod._extract(self._with_manifest(manifest, files), self.root / "w")
        self.assertIn("unsafe path in manifest", str(ctx.exception))
        self.assertFalse(outside.exists())

    def test_malformed_entry_is_a_backup_error_not_a_crash(self):
        files = {"a.txt": self.body}
        manifest = json.loads(_manifest_for(files))
        manifest["files"]["a.txt"]["bytes"] = "five"
        with self.assertRaises(BackupError) as ctx:
            backup_mod._extract(self._with_manifest(manifest, files), self.root / "w")
        self.assertIn("malformed", str(ctx.exception))

    def test_manifest_that_drops_a_file_is_detected(self):
        files = {"a.txt": self.body, "b.txt": b"more"}
        manifest = json.loads(_manifest_for(files))
        del manifest["files"]["b.txt"]
        with self.assertRaises(BackupError) as ctx:
            backup_mod._extract(self._with_manifest(manifest, files), self.root / "w")
        self.assertIn("unexpected file", str(ctx.exception))

    def test_manifest_that_adds_a_missing_file_is_detected(self):
        files = {"a.txt": self.body}
        manifest = json.loads(_manifest_for(files))
        manifest["files"]["ghost.txt"] = {"sha256": "0" * 64, "bytes": 1}
        with self.assertRaises(BackupError) as ctx:
            backup_mod._extract(self._with_manifest(manifest, files), self.root / "w")
        self.assertIn("missing file", str(ctx.exception))

    def test_wrong_format_is_refused(self):
        files = {"a.txt": self.body}
        manifest = json.loads(_manifest_for(files))
        manifest["format"] = "something-else"
        with self.assertRaises(BackupError):
            backup_mod._extract(self._with_manifest(manifest, files), self.root / "w")


class ZipBombTests(unittest.TestCase):
    def test_declared_size_over_the_limit_is_refused_before_writing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "w"
        big = b"\0" * (2 * 1024 * 1024)  # compresses to almost nothing
        raw = _zip_of([("manifest.json", _manifest_for({"big.bin": big}), None),
                       ("data/big.bin", big, None)])
        self.assertLess(len(raw), 100_000)  # a small file that expands to 2 MiB
        with mock.patch.object(backup_mod, "MAX_RESTORE_BYTES", 1024 * 1024):
            with self.assertRaises(BackupError) as ctx:
                backup_mod._extract(raw, root)
        self.assertIn("restore limit", str(ctx.exception))
        self.assertFalse((root / "data" / "big.bin").exists())

    def test_oversized_manifest_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raw = _zip_of([("manifest.json", b"{" + b" " * 5000 + b"}", None)])
        with mock.patch.object(backup_mod, "MAX_MANIFEST_BYTES", 100):
            with self.assertRaises(BackupError):
                backup_mod._extract(raw, Path(tmp.name) / "w")


class ExportCannotReachOtherUsersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "home"
        cls.svc = Service(cls.home, ScriptedModel(good_responder), journal_key=KEY)
        cls.alice_key = cls.svc.create_user("Alice")["key"]
        cls.bob_key = cls.svc.create_user("Bob")["key"]
        bob = cls.svc.users.get(cls.svc.login("Bob", cls.bob_key)["user"]["id"])
        cid = cls.svc.new_conversation(bob)["id"]
        cls.svc.chat(bob, f"remember {BOB_NOTE}", conversation=cid)
        cls.bob_token = cls.svc.login("Bob", cls.bob_key)["token"]
        cls.alice_token = cls.svc.login("Alice", cls.alice_key)["token"]
        cls.server = make_server(cls.svc, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def _post(self, path: str, token: str, payload: dict) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", path, body=json.dumps(payload), headers={
            "X-Requested-With": "mahiki", "Content-Type": "application/json", "Authorization": f"Bearer {token}",
            **device_headers(self.svc, token=token)})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, body

    def _get(self, path: str, token: str) -> bytes:
        status, body = self._post(path, token, {"key": self.alice_key if token == self.alice_token else self.bob_key})
        self.assertEqual(status, 200)
        return body

    def test_alice_token_with_bobs_key_gets_nothing(self):
        status, body = self._post("/api/v1/export", self.alice_token, {"key": self.bob_key})
        self.assertEqual(status, 401)
        self.assertNotIn(b"PK", body[:2])

    def test_route_ignores_any_name_or_user_parameter(self):
        # Alice asks for Bob by name in the body; the answer is still Alice's own data.
        status, body = self._post("/api/v1/export", self.alice_token,
                                  {"key": self.alice_key, "user": "Bob", "name": "Bob"})
        self.assertEqual(status, 200)
        self.assertNotIn(BOB_NOTE.encode(), body)
        zf = zipfile.ZipFile(io.BytesIO(body))
        self.assertNotIn(BOB_NOTE, zf.read(next(n for n in zf.namelist() if n.endswith("memory.json"))).decode())

    def test_bobs_token_gets_bobs_data_only(self):
        body = self._get("/api/v1/export", self.bob_token)  # Bob's key and token
        self.assertIn(BOB_NOTE.encode(), zipfile.ZipFile(io.BytesIO(body)).read(
            next(n for n in zipfile.ZipFile(io.BytesIO(body)).namelist() if n.endswith("conversations.json"))))

    def test_cli_export_with_another_users_key_is_refused(self):
        out = Path(self.tmp.name) / "stolen.zip"
        args = Namespace(user="Alice", out=str(out))
        with mock.patch.dict(os.environ, {"MAHIKI_KEY": self.bob_key}):
            code = cli._run_export(self.svc, args)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())

    def test_export_never_overwrites_an_existing_file(self):
        out = Path(self.tmp.name) / "once.zip"
        out.write_bytes(b"keep me")
        args = Namespace(user="Bob", out=str(out))
        with mock.patch.dict(os.environ, {"MAHIKI_KEY": self.bob_key}):
            self.assertEqual(cli._run_export(self.svc, args), 1)
        self.assertEqual(out.read_bytes(), b"keep me")


class BackupOfRealDataTamperTests(unittest.TestCase):
    def test_a_real_backup_with_one_byte_changed_in_a_journal_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "home"
        make_home(home)
        archive = create_backup(home, Path(tmp.name) / "bk")
        with zipfile.ZipFile(archive) as zf:
            members = [(i.filename, zf.read(i)) for i in zf.infolist()]
        patched = []
        for name, body in members:
            if name.endswith("journal.jsonl") and not name.endswith("manifest.json"):
                body = body.replace(b'"who"', b'"WHO"', 1)  # bytes changed, manifest left as it was
            patched.append((name, body, None))
        archive.write_bytes(_zip_of(patched))
        with self.assertRaises(BackupError):
            restore_backup(archive, Path(tmp.name) / "t")


if __name__ == "__main__":
    unittest.main()
