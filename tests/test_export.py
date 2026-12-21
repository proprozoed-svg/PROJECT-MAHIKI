"""Per-user export: only that user's data, no keys, size cap, consistency under writes, HTTP route."""
import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mahiki import export as export_mod
from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.service import ApiError, Service
from tests.support import good_responder

ALICE_NOTE = "alice private garden plan"
BOB_NOTE = "bob secret harbour plan"


def _read_zip(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return {name.split("/", 1)[1]: zf.read(name) for name in zf.namelist()}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.alice_key = self.svc.create_user("Alice")["key"]
        self.bob_key = self.svc.create_user("Bob")["key"]
        self.alice = self.svc.users.get(self.svc.login("Alice", self.alice_key)["user"]["id"])
        self.bob = self.svc.users.get(self.svc.login("Bob", self.bob_key)["user"]["id"])
        self.alice_token = self.svc.login("Alice", self.alice_key)["token"]
        self._fill(self.alice, ALICE_NOTE)
        self._fill(self.bob, BOB_NOTE)

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def _fill(self, user, note):
        cid = self.svc.new_conversation(user)["id"]
        self.svc.chat(user, f"tell me about {note}", conversation=cid)
        with self.svc.workspaces.locked(user.id) as ws:
            entry = ws.memory.write(note, source="test", author="user")
            ws.memory.accept(entry.id)
        self.svc.create_task(user, {"goal": f"tidy {note}", "grants": ["fs.write"], "steps": [{"tool": "fs.write",
                                                                        "args": {"path": "a.txt"}}]})

    def test_export_has_only_the_named_users_data(self):
        raw, manifest = self.svc.export_user(self.alice)
        files = _read_zip(raw)
        blob = b"".join(files.values()).decode("utf-8", "replace")
        self.assertIn(ALICE_NOTE, blob)
        self.assertNotIn(BOB_NOTE, blob)
        self.assertNotIn("Bob", blob)  # no other user's name
        self.assertNotIn(self.bob.id, blob)  # no other user's id (Alice's own owner id is fine)
        self.assertNotIn(self.alice_key, blob)
        self.assertNotIn(self.bob_key, blob)
        self.assertNotIn(self.alice_token, blob)
        self.assertNotIn("key_hash", blob)
        self.assertEqual(manifest["counts"]["memory_facts"], 1)
        self.assertEqual(manifest["counts"]["conversations"], 1)
        self.assertEqual(manifest["counts"]["background_tasks"], 1)

    def test_manifest_hashes_match_files(self):
        import hashlib

        raw, manifest = self.svc.export_user(self.alice)
        files = _read_zip(raw)
        self.assertIn("manifest.json", files)
        for name, meta in manifest["files"].items():
            self.assertEqual(hashlib.sha256(files[name]).hexdigest(), meta["sha256"], name)
            self.assertEqual(len(files[name]), meta["bytes"], name)
        self.assertIn("not_included", manifest)

    def test_size_cap_refuses_before_building(self):
        with mock.patch.object(export_mod, "MAX_EXPORT_BYTES", 10):
            with self.assertRaises(ApiError) as ctx:
                self.svc.export_user(self.alice)
        self.assertEqual(ctx.exception.status, 413)

    def test_counts_match_files_while_the_server_writes(self):
        stop = threading.Event()

        def writer():
            while not stop.is_set():
                try:
                    cid = self.svc.new_conversation(self.alice)["id"]
                    self.svc.chat(self.alice, "a quick note", conversation=cid)
                except ApiError:
                    return  # conversation limit reached; enough writes done
        thread = threading.Thread(target=writer)
        thread.start()
        try:
            for _ in range(3):
                raw, manifest = self.svc.export_user(self.alice)
                files = _read_zip(raw)
                convs = json.loads(files["conversations.json"])
                self.assertEqual(manifest["counts"]["conversations"], len(convs))
                for conv in convs:
                    self.assertEqual(len(conv["turns"]) % 2, 0)  # a turn pair is never split
        finally:
            stop.set()
            thread.join()

    def test_http_route_needs_a_token_and_returns_the_zip(self):
        server = make_server(self.svc, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/api/v1/export", headers={"X-Requested-With": "mahiki"})
            self.assertEqual(conn.getresponse().status, 401)
            conn.close()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/api/v1/export", headers={
                "X-Requested-With": "mahiki", "Authorization": f"Bearer {self.alice_token}"})
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Type"), "application/zip")
            self.assertIn("attachment", resp.getheader("Content-Disposition"))
            self.assertNotIn(BOB_NOTE.encode(), body)
            self.assertTrue(any(n.endswith("/manifest.json") for n in zipfile.ZipFile(io.BytesIO(body)).namelist()))
        finally:
            server.shutdown()
            server.server_close()

    def test_export_is_journaled_without_content(self):
        self.svc.export_user(self.alice)
        lines = Path(self.tmp.name, "users").rglob("journal.jsonl")
        text = "".join(p.read_text(encoding="utf-8") for p in lines)
        self.assertIn("export_created", text)
        self.assertNotIn(ALICE_NOTE, text)


if __name__ == "__main__":
    unittest.main()
