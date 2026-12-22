"""HTTP JSON API for the Mahiki agent bridge (standard library only).

Every route except GET /v1/health needs ``Authorization: Bearer <token>``.
The token is one shared family secret, so the bridge binds to 127.0.0.1 by
default. Reach it from other devices through a private tunnel such as
Tailscale, not by opening a port on the internet.
"""

from __future__ import annotations

import hmac
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .core import ORB_SCHEMA, SCHEMA, Bridge, BridgeError

MAX_REQUEST_BYTES = 64 * 1024
SOCKET_TIMEOUT_S = 30  # a client that stops sending frees its thread


def _int_param(query: dict, name: str, default: int) -> int:
    raw = query.get(name, [None])[0]
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise BridgeError(400, f"{name} must be an integer") from None


def _required(body: dict, name: str):
    if name not in body:
        raise BridgeError(400, f"{name} is required")
    return body[name]


# (method, path regex, handler(bridge, groups, body, query) -> (status, payload))
ROUTES = [
    ("GET", r"/v1/agents", lambda b, g, body, q: (200, {"agents": b.list_agents()})),
    ("POST", r"/v1/agents", lambda b, g, body, q: (201, b.register_agent(
        body.get("id"), body.get("name"), body.get("role", ""), body.get("capabilities") or []))),
    ("POST", r"/v1/agents/([^/]+)/heartbeat", lambda b, g, body, q: (200, b.heartbeat(
        g[0], body.get("state", "idle"), body.get("activity", "")))),
    ("GET", r"/v1/agents/([^/]+)/inbox", lambda b, g, body, q: (200, b.inbox(
        g[0], _int_param(q, "limit", 50)))),
    ("POST", r"/v1/agents/([^/]+)/ack", lambda b, g, body, q: (200, b.ack(
        g[0], _required(body, "seq")))),
    ("POST", r"/v1/tasks", lambda b, g, body, q: (201, b.create_task(
        body.get("label"), body.get("goal", ""), body.get("id")))),
    ("GET", r"/v1/tasks", lambda b, g, body, q: (200, {"tasks": b.list_tasks(
        q.get("status", [None])[0])})),
    ("GET", r"/v1/tasks/([^/]+)", lambda b, g, body, q: (200, b.get_task(g[0]))),
    ("PATCH", r"/v1/tasks/([^/]+)", lambda b, g, body, q: (200, b.set_task_status(
        g[0], _required(body, "status")))),
    ("POST", r"/v1/tasks/([^/]+)/members", lambda b, g, body, q: (200, b.join_task(
        g[0], _required(body, "agent_id"), body.get("role", "")))),
    ("DELETE", r"/v1/tasks/([^/]+)/members/([^/]+)", lambda b, g, body, q: (200, b.leave_task(
        g[0], g[1]))),
    ("GET", r"/v1/tasks/([^/]+)/orb", lambda b, g, body, q: (200, b.orb(g[0]))),
    ("GET", r"/v1/orbs", lambda b, g, body, q: (200, {
        "schema": ORB_SCHEMA,
        "orbs": b.orbs(include_closed=q.get("include_closed", ["0"])[0] == "1")})),
    ("POST", r"/v1/messages", lambda b, g, body, q: (201, b.send_message(
        body.get("from_agent"), _required(body, "body"), body.get("kind", "note"),
        body.get("to_agent"), body.get("to_task")))),
]

_COMPILED = [(method, re.compile(pattern), fn) for method, pattern, fn in ROUTES]


def make_handler(bridge: Bridge, token: str):
    token_bytes = token.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "MahikiBridge/1"
        protocol_version = "HTTP/1.1"
        timeout = SOCKET_TIMEOUT_S
        body_unread = False

        def log_message(self, format, *args):  # keep test and service logs quiet
            pass

        def _send(self, status: int, payload) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if self.body_unread:  # left on the connection, it would be read as the next request
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return False
            return hmac.compare_digest(header[len("Bearer "):].encode("utf-8"), token_bytes)

        def _body_length(self) -> int:
            """The size of the body. Refuses a request whose end is unclear, because the bridge and a proxy
            in front of it could disagree on where the next request starts."""
            lengths = self.headers.get_all("Content-Length") or []
            if self.headers.get("Transfer-Encoding") is not None:
                raise BridgeError(400, "send a Content-Length, not Transfer-Encoding")
            if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,18}", lengths[0].strip())):
                raise BridgeError(400, "bad Content-Length")
            return int(lengths[0]) if lengths else 0

        def _read_body(self, length: int) -> dict:
            if length > MAX_REQUEST_BYTES:
                raise BridgeError(413, f"request body must be at most {MAX_REQUEST_BYTES} bytes")
            raw = self.rfile.read(length) if length else b""
            if len(raw) != length:
                raise BridgeError(400, "the request body was cut off")
            self.body_unread = False
            if not raw:
                return {}
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):  # bad UTF-8 is a ValueError too
                raise BridgeError(400, "body must be UTF-8 JSON") from None
            if not isinstance(body, dict):
                raise BridgeError(400, "body must be a JSON object")
            return body

        def _dispatch(self, method: str) -> None:
            self.body_unread = True  # until the request is known to have none, or it has been read
            try:
                length = self._body_length()
                url = urlsplit(self.path)
            except BridgeError as exc:
                self._send(exc.status, {"error": exc.message})
                return
            except ValueError:
                self._send(400, {"error": "bad address"})
                return
            self.body_unread = length > 0
            path = url.path.rstrip("/") or "/"
            if method == "GET" and path == "/v1/health":
                self._send(200, {"ok": True, "schema": SCHEMA})
                return
            if not self._authorized():
                self._send(401, {"error": "missing or wrong bearer token"})
                return
            try:
                path_matched = False
                for route_method, pattern, fn in _COMPILED:
                    match = pattern.fullmatch(path)
                    if match is None:
                        continue
                    path_matched = True
                    if route_method != method:
                        continue
                    body = self._read_body(length) if method in ("POST", "PATCH") else {}
                    status, payload = fn(bridge, match.groups(), body, parse_qs(url.query))
                    self._send(status, payload)
                    return
                if path_matched:
                    self._send(405, {"error": "method not allowed"})
                else:
                    self._send(404, {"error": "no such route"})
            except BridgeError as exc:
                self._send(exc.status, {"error": exc.message})
            except TimeoutError:  # the client stopped sending; there is nobody to answer
                self.close_connection = True
            except Exception:  # never leak a traceback to a client
                self._send(500, {"error": "internal error"})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def do_PUT(self):  # no PUT routes; answered as JSON 405 instead of HTML 501
            self._dispatch("PUT")

    return Handler


def build_server(bridge: Bridge, token: str, host: str = "127.0.0.1", port: int = 8787):
    """Return a ready-to-run HTTP server. Call serve_forever() on it."""
    if not token or len(token) < 16:
        raise ValueError("bridge token must be at least 16 characters")
    server = ThreadingHTTPServer((host, port), make_handler(bridge, token))
    server.daemon_threads = True
    return server
