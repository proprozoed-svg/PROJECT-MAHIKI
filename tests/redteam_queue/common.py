"""Shared helpers for the queue and desktop break tests.

Each attack is a function registered with @attack. It returns (passed, proof):
passed is True when the code behaved safely, proof is one short line of evidence.
Every attack runs in its own temporary folder. Nothing here touches the real desktop:
backends are fakes, and the few real subprocesses only run python or sleep and write into the temp folder.

These files are not named test_*.py, so `python -m unittest` in CI does not pick them up.
Run them with: python tests/redteam_queue/run_all.py
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from mahiki.background import BackgroundStore, BackgroundWorker, validate_new_task  # noqa: E402
from mahiki.desktop import DesktopTools, FakeBackend  # noqa: E402
from mahiki.journal import Journal  # noqa: E402

ATTACKS: list[dict] = []


def attack(num: str, title: str, area: str, severity: str, fix: str):
    """Register an attack. severity is the impact if it FAILs."""
    def wrap(fn):
        ATTACKS.append({"num": num, "title": title, "area": area, "severity": severity, "fix": fix, "fn": fn})
        return fn
    return wrap


class FakeWorkspaces:
    """The two things the worker needs from the server's registry: a journal and a file lock per user."""

    def __init__(self, root):
        self.root = Path(root)
        self.journals: dict[str, Journal] = {}
        self.locks: dict[str, threading.Lock] = {}

    def journal_for(self, uid):
        return self.journals.setdefault(uid, Journal(self.root / uid / "journal.jsonl"))

    def file_lock(self, uid):
        return self.locks.setdefault(uid, threading.Lock())

    def ensure_folder(self, uid):
        folder = self.root / uid
        (folder / "sandbox").mkdir(parents=True, exist_ok=True)
        return folder

    def safe_mode_engaged(self):
        return False

    def known_owners(self):
        return []


class Clock:
    def __init__(self, start: float = 1_000_000.0):
        self.now = start

    def __call__(self):
        return self.now


def tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="rtq-"))


def setup(backend=None, desktop_dry_run=False, clock=None, tmp: Path | None = None, blocklist=()):
    tmp = tmp or tmpdir()
    store = BackgroundStore(tmp / "bg.sqlite", clock=clock or time.time)
    ws = FakeWorkspaces(tmp)
    backend = backend if backend is not None else FakeBackend(["Editor - notes.txt"])
    worker = BackgroundWorker(store, ws, desktop=DesktopTools(backend, dry_run=desktop_dry_run, blocklist=blocklist))
    return store, ws, worker, backend


def new(store, owner, body):
    return store.create(owner, validate_new_task(body))


def open_task(app="Editor", extra=None, **kw):
    args = {"name": app, **(extra or {})}
    body = {"goal": "open", "grants": ["app.open"], "app_scope": [app], "dry_run": False,
            "steps": [{"tool": "app.open", "args": args}]}
    body.update(kw)
    return body


def drive(worker, rounds=20):
    """Run the worker until nothing is left to run."""
    for _ in range(rounds):
        if not worker.run_once():
            return


def approve_and_run(store, worker, owner, task_id, rounds=20):
    """Run until the task asks for approval, approve it, and run again."""
    drive(worker, rounds)
    t = store.get(owner, task_id)
    if t and t["state"] == "needs_approval":
        store.decide(owner, task_id, True)
        drive(worker, rounds)
    return store.get(owner, task_id)


def state(store, owner, task_id):
    t = store.get(owner, task_id)
    return t["state"] if t else None


def events(store, owner, task_id):
    return [e["event"] for e in store.get(owner, task_id)["log"]]


# --- HTTP ------------------------------------------------------------------

class Server:
    """A real API server on a free loopback port, over a real Service."""

    def __init__(self, admin_key: str | None = None, **service_kw):
        from mahiki.adapters import ScriptedModel
        from mahiki.api import make_server
        from mahiki.service import Service

        self.tmp = tmpdir()
        self.svc = Service(self.tmp, ScriptedModel(lambda s, u: "{}"), **service_kw)
        self.httpd = make_server(self.svc, port=0, admin_key=admin_key)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def user(self, name):
        made = self.svc.create_user(name)
        token = self.svc.login(name, made["key"])["token"]
        return made["user"]["id"], token

    def call(self, method, path, body=None, token=None, headers=None, raw: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/json", "Host": f"127.0.0.1:{self.port}", "X-Requested-With": "mahiki"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        from tests.support import device_headers  # every route needs a registered device since the backend round
        h.update(device_headers(self.svc, path, body, token))
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, "/api/v1" + path, body=data, headers=h)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        conn.close()
        try:
            return resp.status, json.loads(text)
        except ValueError:
            return resp.status, text

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.svc.close()


def py(code: str, *args: str, env=None, timeout=30) -> "subprocess.CompletedProcess":
    import subprocess

    return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True,
                          timeout=timeout, env=env, cwd=str(ROOT))
