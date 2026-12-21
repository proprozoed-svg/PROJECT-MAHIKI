"""Tests for admin key rotation: the old key stops at once, on a running server, with no restart."""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.__main__ import main
from mahiki.admin_key import ADMIN_FILE, AdminKeys, digest
from mahiki.api import make_server
from mahiki.service import Service
from tests.support import good_responder
from tests.support import device_headers

ENV_KEY = "adm_env_key_for_rotation_tests"


class RotationOnRunningServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.server = make_server(self.svc, port=0, admin_key=ENV_KEY)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.svc.close()
        self.tmp.cleanup()

    def post(self, name, key, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=10)
        conn.request(
            "POST", "/api/v1/users", body=json.dumps({"name": name}).encode(),
            headers={"X-Requested-With": "mahiki", "X-Admin-Key": key, "Content-Type": "application/json",
                     **device_headers(self.svc)},
        )
        resp = conn.getresponse()
        status = resp.status
        resp.read()
        conn.close()
        return status

    def test_the_env_key_works_before_any_rotation(self):
        self.assertEqual(self.post("Before", ENV_KEY), 201)

    def test_after_rotation_the_old_key_stops_at_once_and_the_new_one_works(self):
        new_key = self.svc.rotate_admin_key()
        self.assertEqual(self.post("OldKey", ENV_KEY), 403)
        self.assertEqual(self.post("NewKey", new_key), 201)

    def test_a_rotation_made_by_another_process_applies_to_the_running_server(self):
        # The CLI is a separate process with its own Service on the same root.
        other = Service(self.tmp.name, ScriptedModel(good_responder))
        try:
            new_key = other.rotate_admin_key()
        finally:
            other.close()
        self.assertEqual(self.post("OldKey", ENV_KEY), 403)
        self.assertEqual(self.post("NewKey", new_key), 201)

    def test_the_rotated_key_works_even_if_the_env_key_is_removed(self):
        new_key = self.svc.rotate_admin_key()
        self.server.admin_key = None  # as if MAHIKI_ADMIN_KEY were unset at the next start
        self.assertEqual(self.post("NewKey", new_key), 201)

    def test_a_locked_old_key_cannot_block_the_new_key_from_the_same_address(self):
        for i in range(5):
            self.post(f"Bad{i}", "adm_wrong_key_xxxxxxxxxxx")
        new_key = self.svc.rotate_admin_key()
        self.assertEqual(self.post("NewKey", new_key), 201)

    def test_the_stored_file_holds_a_digest_not_the_key(self):
        new_key = self.svc.rotate_admin_key()
        text = (Path(self.tmp.name) / ADMIN_FILE).read_text(encoding="utf-8")
        self.assertNotIn(new_key, text)
        self.assertIn(digest(new_key).hex(), text)

    def test_a_new_key_is_long_and_different_each_time(self):
        first = self.svc.rotate_admin_key()
        second = self.svc.rotate_admin_key()
        self.assertGreaterEqual(len(first), 20)
        self.assertNotEqual(first, second)
        self.assertEqual(self.post("OnlyLatest", first), 403)

    def test_a_rotation_is_journaled_without_the_key(self):
        new_key = self.svc.rotate_admin_key()
        log = (Path(self.tmp.name) / "auth.jsonl").read_text(encoding="utf-8")
        self.assertIn("admin_key_rotated", log)
        self.assertNotIn(new_key, log)


class UnreadableStoredKeyFailsClosed(unittest.TestCase):
    def test_a_corrupt_admin_file_refuses_even_the_env_key(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            with open(os.path.join(root, ADMIN_FILE), "w", encoding="utf-8") as f:
                f.write("not json")
            server = make_server(svc, port=0, admin_key=ENV_KEY)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
                conn.request("POST", "/api/v1/users", body=b'{"name":"X"}',
                             headers={"X-Requested-With": "mahiki", "X-Admin-Key": ENV_KEY,
                                      "Content-Type": "application/json", **device_headers(svc)})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
                svc.close()


class RotateCommand(unittest.TestCase):
    def test_the_cli_prints_one_new_key_and_the_old_key_stops(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
            os.environ, {"MAHIKI_HOME": root, "MAHIKI_ADMIN_KEY": ENV_KEY}
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["rotate-admin-key"])
            self.assertEqual(code, 0)
            text = out.getvalue()
            new_key = [line for line in text.splitlines() if line.startswith("adm_")][0]
            self.assertGreaterEqual(len(new_key), 20)
            self.assertIn("MAHIKI_ADMIN_KEY is still set", text)
            svc = Service(root, ScriptedModel(good_responder))
            try:
                self.assertEqual(svc.admin_keys.stored_digest(), digest(new_key))
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
