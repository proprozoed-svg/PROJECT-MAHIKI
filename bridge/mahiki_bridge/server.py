"""HTTP JSON API for the Mahiki agent bridge (standard library only).

Every route except GET /v1/health needs ``Authorization: Bearer <token>``. There are two kinds:

* the family token, for the owner or whatever starts the agents. It registers agents, hands out their
  tokens and sees everything. It cannot speak, report or mark messages as read for an agent.
* an agent's own token, made when it is registered. It acts as that agent only.

Give an agent its own token and never the family token. The bridge binds to 127.0.0.1 by default. Reach it from
other devices through a private tunnel such as Tailscale, not by opening a port on the internet.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .core import ORB_SCHEMA, SCHEMA, Bridge, BridgeError

MAX_REQUEST_BYTES = 64 * 1024
SOCKET_TIMEOUT_S = 30  # a client that stops sending frees its thread, and a whole request must arrive within this
MAX_CONNECTIONS = 100
WRONG_TOKENS_PER_MINUTE = 100  # from one address; past this they get 429 and a line in the console
MAX_ADDRESSES = 1000  # remembered for that count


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


def _family(who: str | None) -> None:
    if who is not None:
        raise BridgeError(403, "this needs the family token")


def _self(who: str | None, agent_id) -> None:
    if who is None:
        raise BridgeError(403, "this needs the agent's own token, not the family token")
    if who != agent_id:
        raise BridgeError(403, "an agent can only act as itself")


def _family_or_self(who: str | None, agent_id) -> None:
    if who is not None:
        _self(who, agent_id)


def _family_or_maker(b: Bridge, who: str | None, task_id: str) -> None:
    if who is not None and b.made_by(task_id) != who:
        raise BridgeError(403, "only the family token, or the agent that made the task, can do this")


def _delete_task(b: Bridge, who: str | None, task_id: str):
    _family_or_maker(b, who, task_id)
    if who is not None and b.others_wrote_in(task_id, who):  # a "stop" must not vanish unread
        raise BridgeError(409, "other agents wrote in this task, so only the family token can delete it; set its status instead")
    return 200, b.delete_task(task_id)


def _may_leave(b: Bridge, who: str | None, task_id: str, agent_id: str) -> None:
    if who != agent_id:
        _family_or_maker(b, who, task_id)


def _family_or_member(b: Bridge, who: str | None, task_id: str) -> None:
    if who is not None and b.made_by(task_id) != who and not b.is_member(task_id, who):
        raise BridgeError(403, "only members of the task can change it")


def _register(b: Bridge, body: dict):
    agent = b.register_agent(body.get("id"), body.get("name"), body.get("role", ""), body.get("capabilities") or [])
    token = b.issue_token(agent["id"], only_if_none=True)
    return 201, {**agent, "token": token} if token else agent


# (method, path regex, handler(bridge, groups, body, query, who) -> (status, payload)). `who` is the agent whose token
# was sent, or None for the family token. The first call in a handler says who may use the route.
ROUTES = [
    ("GET", r"/v1/agents", lambda b, g, body, q, who: (200, {"agents": b.list_agents()})),
    ("POST", r"/v1/agents", lambda b, g, body, q, who: _family(who) or _register(b, body)),
    ("POST", r"/v1/agents/([^/]+)/token", lambda b, g, body, q, who: _family(who) or (200, {
        "agent_id": g[0], "token": b.issue_token(g[0])})),
    ("POST", r"/v1/agents/([^/]+)/heartbeat", lambda b, g, body, q, who: _self(who, g[0]) or (200, b.heartbeat(
        g[0], body.get("state", "idle"), body.get("activity", "")))),
    ("GET", r"/v1/agents/([^/]+)/inbox", lambda b, g, body, q, who: _family_or_self(who, g[0]) or (200, b.inbox(
        g[0], _int_param(q, "limit", 50)))),
    ("POST", r"/v1/agents/([^/]+)/ack", lambda b, g, body, q, who: _self(who, g[0]) or (200, b.ack(
        g[0], _required(body, "seq")))),
    ("POST", r"/v1/tasks", lambda b, g, body, q, who: (201, b.create_task(
        body.get("label"), body.get("goal", ""), body.get("id"), created_by=who))),
    ("GET", r"/v1/tasks", lambda b, g, body, q, who: (200, {"tasks": b.list_tasks(
        q.get("status", [None])[0])})),
    ("GET", r"/v1/tasks/([^/]+)", lambda b, g, body, q, who: (200, b.get_task(g[0]))),
    ("PATCH", r"/v1/tasks/([^/]+)", lambda b, g, body, q, who: _family_or_member(b, who, g[0]) or (
        200, b.set_task_status(g[0], _required(body, "status")))),
    ("DELETE", r"/v1/tasks/([^/]+)", lambda b, g, body, q, who: _delete_task(b, who, g[0])),
    ("POST", r"/v1/tasks/([^/]+)/members", lambda b, g, body, q, who: _family_or_maker(b, who, g[0]) or (
        200, b.join_task(g[0], _required(body, "agent_id"), body.get("role", "")))),
    ("DELETE", r"/v1/tasks/([^/]+)/members/([^/]+)", lambda b, g, body, q, who: _may_leave(b, who, *g) or (
        200, b.leave_task(g[0], g[1]))),
    ("GET", r"/v1/tasks/([^/]+)/orb", lambda b, g, body, q, who: (200, b.orb(g[0]))),
    ("GET", r"/v1/orbs", lambda b, g, body, q, who: (200, {
        "schema": ORB_SCHEMA,
        "orbs": b.orbs(include_closed=q.get("include_closed", ["0"])[0] == "1")})),
    ("POST", r"/v1/messages", lambda b, g, body, q, who: _self(who, body.get("from_agent", who)) or (
        201, b.send_message(who, _required(body, "body"), body.get("kind", "note"),
                            body.get("to_agent"), body.get("to_task")))),
]

_COMPILED = [(method, re.compile(pattern), fn) for method, pattern, fn in ROUTES]


class _WrongTokens:
    """Counts wrong tokens per address for a minute, to report them. A right token always works: programs on one computer
    and everyone behind a local tunnel share an address, so refusing it would let any of them lock the owner out. Long
    random tokens are what stops guessing (see MIN_TOKEN)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, list[float]] = {}  # address -> [window start, wrong tokens]

    def full(self, address: str) -> bool:
        with self._lock:
            start, wrong = self._seen.get(address, (0.0, 0))
            return wrong >= WRONG_TOKENS_PER_MINUTE and time.monotonic() - start < 60

    def add(self, address: str) -> None:
        now = time.monotonic()
        with self._lock:
            entry = self._seen.get(address)
            if entry is None or now - entry[0] >= 60:
                self._seen.pop(address, None)
                if len(self._seen) >= MAX_ADDRESSES:
                    del self._seen[next(iter(self._seen))]  # the oldest window
                entry = self._seen[address] = [now, 0]
            entry[1] += 1
            count = entry[1]
        if count in (1, WRONG_TOKENS_PER_MINUTE):  # at most two lines a minute for each address
            print(f"bridge: {count} wrong token(s) from {address} in the last minute", file=sys.stderr, flush=True)


class _Server(ThreadingHTTPServer):
    """One thread per connection, up to MAX_CONNECTIONS. When full, a new one takes the place of the connection that has
    waited longest without a whole request, so silent or slow ones cannot shut the agents out. A request that is
    being answered is never cut off for this."""

    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *args) -> None:
        self._conn_lock = threading.Lock()
        self._open: set[socket.socket] = set()
        self._waiting: dict[socket.socket, float] = {}  # no whole request yet -> waiting since
        super().__init__(*args)

    def process_request(self, request, client_address) -> None:
        with self._conn_lock:
            if len(self._open) >= MAX_CONNECTIONS and self._waiting:
                self._cut(min(self._waiting, key=self._waiting.get))
            room = len(self._open) < MAX_CONNECTIONS
            if room:
                self._open.add(request)
                self._waiting[request] = time.monotonic()
        if not room:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # no thread was started, so nothing else gives the place back
            self._forget(request)
            raise

    def _cut(self, request) -> None:
        self._waiting.pop(request, None)
        self._open.discard(request)
        with contextlib.suppress(OSError):
            request.shutdown(socket.SHUT_RDWR)

    def _forget(self, request) -> None:
        with self._conn_lock:
            self._waiting.pop(request, None)
            self._open.discard(request)

    def shutdown_request(self, request) -> None:
        self._forget(request)
        super().shutdown_request(request)

    def wait_for_request(self, request) -> None:
        with self._conn_lock:
            if request in self._open:
                self._waiting[request] = time.monotonic()

    def request_arrived(self, request) -> bool:
        """The whole request is here. False when the connection was cut meanwhile: what arrived may be only part."""
        with self._conn_lock:
            return self._waiting.pop(request, None) is not None

    def service_actions(self) -> None:
        """Runs about twice a second. The read timeout starts again with every byte; this limit does not."""
        oldest = time.monotonic() - self.RequestHandlerClass.timeout
        with self._conn_lock:
            for request in [r for r, since in self._waiting.items() if since < oldest]:
                self._cut(request)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if not isinstance(exc, OSError):  # a client that hangs up is normal
            print(f"bridge: request failed ({type(exc).__name__})", file=sys.stderr, flush=True)


def make_handler(bridge: Bridge, token: str):
    token_bytes = token.encode("utf-8")
    wrong = _WrongTokens()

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

        def handle_one_request(self) -> None:
            self.server.wait_for_request(self.connection)
            super().handle_one_request()

        def _who(self) -> str | None:
            """The agent whose token this is, or None for the family token. Raises 401 or 429."""
            header, address = self.headers.get("Authorization", ""), self.client_address[0]
            given = header[len("Bearer "):] if header.startswith("Bearer ") else ""
            agent = bridge.agent_for_token(given) if given.startswith("agt_") else None
            if agent is not None:
                return agent
            if hmac.compare_digest(given.encode("utf-8", "surrogateescape"), token_bytes):
                return None
            if wrong.full(address):
                raise BridgeError(429, "too many wrong tokens from this address")
            if given:
                wrong.add(address)
            raise BridgeError(401, "missing or wrong bearer token")

        def _body_length(self) -> int:
            """The size of the body. Refuses a request whose end is unclear, because the bridge and a proxy
            in front of it could disagree on where the next request starts."""
            if self.headers.defects or any("\n" in value or "\r" in value for value in self.headers.values()):
                raise BridgeError(400, "bad header")  # such as a space before the colon: the rest was not read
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
            try:
                who = self._who()
                path_matched = False
                for route_method, pattern, fn in _COMPILED:
                    match = pattern.fullmatch(path)
                    if match is None:
                        continue
                    path_matched = True
                    if route_method != method:
                        continue
                    body = self._read_body(length) if method in ("POST", "PATCH") else {}
                    if not self.server.request_arrived(self.connection):
                        self.close_connection = True
                        return
                    status, payload = fn(bridge, match.groups(), body, parse_qs(url.query), who)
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
    if token.startswith("agt_"):
        raise ValueError("the family token must not start with agt_, which marks an agent's own token")
    return _Server((host, port), make_handler(bridge, token))
