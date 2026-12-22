"""Shared harness for the intrusion-defence red team.

Each probe states what a safe server does. An AssertionError means the attack worked (NOT SAFE).
Any other exception is a broken probe (ERROR), never a pass. Everything runs against a real server on
loopback. The attacker connects from 127.0.0.2, which the guard treats as an ordinary remote address.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
_keys = tempfile.mkdtemp(prefix="mahiki-redteam-")
os.environ.setdefault("MAHIKI_AUDIT_KEY", os.path.join(_keys, "audit.key"))
os.environ.setdefault("MAHIKI_BACKUP_KEY", os.path.join(_keys, "backup.key"))
os.environ.setdefault("MAHIKI_CREDIT_KEY", os.path.join(_keys, "credit.key"))

from mahiki.adapters import ScriptedModel  # noqa: E402
from mahiki.api import make_server  # noqa: E402
from mahiki.backup import load_key  # noqa: E402
from mahiki.service import Service  # noqa: E402
from tests.support import device_headers, good_responder  # noqa: E402

# Signs the journal heads. The real server keeps it in the OS config folder, where an attacker on the data folder
# cannot read it.
JOURNAL_KEY = load_key(None, create=True)
ADMIN = "correct-admin-key-0123456789"
ATTACKER = "127.0.0.2"
API = "/api/v1"
PROBES: list[tuple[str, str, str, object]] = []


def probe(pid: str, severity: str, title: str):
    def wrap(fn):
        PROBES.append((pid, severity, title, fn))
        return fn
    return wrap


class Box:
    def __init__(self, root: Path, **server) -> None:
        self.root = root
        self.svc = Service(root, ScriptedModel(good_responder), journal_key=load_key(None, create=True))
        self.server = make_server(self.svc, port=0, admin_key=ADMIN, **server)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.svc.close()

    def call(self, method, path, body=None, src="127.0.0.1", token=None, **headers):
        """(status, parsed json). Header names use _ for -."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15, source_address=(src, 0))
        head = {"X-Requested-With": "mahiki", **{k.replace("_", "-"): v for k, v in headers.items()}}
        if token:
            head["Authorization"] = "Bearer " + token
        if (token or head.get("X-Admin-Key") == ADMIN) and "X-Device-Key" not in head:
            head.update(device_headers(self.svc, token=token))  # a stolen session comes with its device here
        if path == "/login" and src != ATTACKER and isinstance(body, dict) and self.svc.find_user(body.get("name")):
            head.update(self.device(body["name"]))  # a family member's own app
        data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
        try:
            conn.request(method, API + path, body=data, headers=head)
            resp = conn.getresponse()
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, None
        finally:
            conn.close()

    def device(self, name="Ana") -> dict:
        """The header of a registered device of this user."""
        return device_headers(self.svc, "/login", {"name": name})

    def user(self, name="Ana"):
        made = self.svc.create_user(name)
        return made["user"]["id"], made["key"]

    def login(self, name, key, src="127.0.0.1"):
        status, body = self.call("POST", "/login", {"name": name, "key": key}, src=src,
                                 **self.device(name))
        assert status == 200, f"login gave {status}"
        return body["token"]

    def raw(self, data: bytes, src="127.0.0.1", wait=1.0) -> bytes:
        """Send raw bytes on one connection, return everything that comes back before a pause.
        A session in the request brings its device key along."""
        found = re.search(rb"Authorization: Bearer (\S+)\r\n", data)
        if found:
            key = device_headers(self.svc, token=found[1].decode())["X-Device-Key"].encode()
            data = data.replace(found[0], found[0] + b"X-Device-Key: " + key + b"\r\n", 1)
        with socket.create_connection(("127.0.0.1", self.port), timeout=5, source_address=(src, 0)) as sock:
            sock.sendall(data)
            sock.settimeout(wait)
            out = b""
            try:
                while chunk := sock.recv(65536):
                    out += chunk
            except (TimeoutError, ConnectionResetError):
                pass
            return out

    def auth_log(self) -> str:
        path = self.root / "auth.jsonl"
        return path.read_text(encoding="utf-8") if path.is_file() else ""


@contextmanager
def box(**server):
    with tempfile.TemporaryDirectory() as tmp:
        b = Box(Path(tmp) / "home", **server)
        try:
            yield b
        finally:
            b.close()


def wait_for(check, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False
