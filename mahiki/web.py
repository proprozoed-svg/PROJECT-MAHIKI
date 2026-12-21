"""Local web UI server. Standard library only. Binds to 127.0.0.1 by default.

Safety:
- Host header must be 127.0.0.1 or localhost (blocks DNS-rebinding tricks).
- POST needs the header X-Requested-With: mahiki. A cross-site form cannot send it, and a
  cross-site fetch with that header needs a preflight, which this server never grants.
- Request bodies are capped at 16 KB.
- One lock serializes all calls into Core, the SQLite stores and the approval queue.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .approvals import ApprovalQueue
from .core import Core
from .memory import Memory
from .web_page import PAGE

MAX_BODY = 16 * 1024
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
PLAN_PATH = re.compile(r"^/api/tasks/([0-9a-f]{32})/plan$")
APPROVAL_PATH = re.compile(r"^/api/approvals/(\d+)$")


class Services:
    def __init__(self, core: Core, memory: Memory, approvals: ApprovalQueue) -> None:
        self.core = core
        self.memory = memory
        self.approvals = approvals
        self.lock = threading.Lock()

    def chat(self, message: str) -> dict[str, Any]:
        with self.lock:
            return asdict(self.core.handle(message))

    def facts(self) -> list[dict[str, Any]]:
        with self.lock:
            return [{"id": e.id, "text": e.text, "source": e.source} for e in self.memory.accepted_all()]

    def forget(self, entry_id: int) -> bool:
        with self.lock:
            return self.memory.forget(entry_id)

    def pending(self) -> list[dict[str, Any]]:
        return [
            {"id": r.id, "task_id": r.task_id, "tool": r.tool, "tier": r.tier, "action": r.action}
            for r in self.approvals.pending()
        ]

    def decide(self, request_id: int, approve: bool) -> bool:
        return self.approvals.decide(request_id, approve)

    def plan(self, task_id: str) -> list[dict[str, Any]]:
        with self.lock:
            return self.core.store.get_plan(task_id)


class Handler(BaseHTTPRequestHandler):
    server_version = "Mahiki"

    def log_message(self, format: str, *args: Any) -> None:  # keep the terminal quiet; no request content in logs
        return

    @property
    def services(self) -> Services:
        return self.server.services  # type: ignore[attr-defined]

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ALLOWED_HOSTS

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "bad host"})
        path = self.path.split("?", 1)[0]
        if path == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/memory":
            return self._json(200, {"facts": self.services.facts()})
        if path == "/api/approvals":
            return self._json(200, {"pending": self.services.pending()})
        match = PLAN_PATH.match(path)
        if match:
            return self._json(200, {"plan": self.services.plan(match.group(1))})
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "bad host"})
        if self.headers.get("X-Requested-With") != "mahiki":
            return self._json(403, {"error": "missing header"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._json(413, {"error": "body too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "expected an object"})

        path = self.path.split("?", 1)[0]
        if path == "/api/chat":
            message = body.get("message")
            if not isinstance(message, str) or len(message) > 4000:
                return self._json(400, {"error": "message must be text up to 4000 chars"})
            return self._json(200, self.services.chat(message))
        if path == "/api/memory/forget":
            entry_id = body.get("id")
            if not isinstance(entry_id, int):
                return self._json(400, {"error": "id must be a number"})
            return self._json(200, {"ok": self.services.forget(entry_id)})
        match = APPROVAL_PATH.match(path)
        if match:
            decision = body.get("decision")
            if decision not in ("approve", "deny"):
                return self._json(400, {"error": "decision must be approve or deny"})
            ok = self.services.decide(int(match.group(1)), decision == "approve")
            return self._json(200 if ok else 404, {"ok": ok})
        self._json(404, {"error": "not found"})


def make_server(core: Core, memory: Memory, approvals: ApprovalQueue,
                host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    if host not in ALLOWED_HOSTS:
        raise ValueError("the UI binds to localhost only")
    server = ThreadingHTTPServer((host, port), Handler)
    server.services = Services(core, memory, approvals)  # type: ignore[attr-defined]
    return server
