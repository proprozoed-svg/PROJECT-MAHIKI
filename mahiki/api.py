"""JSON API v1 over HTTP. Standard library only. See docs/API.md for the contract.

Safety:
- Binds to 127.0.0.1 by default. Any other address needs TLS (certificate and key), or the explicit
  accept_plain_http flag, which prints a loud warning.
- The Host header must be a loopback name or the configured bind host (blocks DNS rebinding).
- Every state-changing request needs the header X-Requested-With: mahiki.
  A cross-site form cannot send it, and this server never grants a preflight.
- Every route except health, create-user and login needs a bearer token from login.
- No CORS headers are sent, so a browser page from another site cannot read responses.
- Bodies are capped at 16 KB. Logs never record request bodies.
- Background tasks: see docs/API.md. Only the owner can see or change a task. Grants cannot be changed.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import itertools
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .audit_summary import route_contract
from . import entry_gate
from .defence import Guard
from .service import ApiError, Service
from .journal import JournalBroken
from .chainlog import ChainBroken

API = "/api/v1"
MAX_BODY = 16 * 1024
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}
HEX32 = r"([0-9a-f]{32})"
INT = r"(\d{1,12})"
HEX32_RE = re.compile(HEX32)

# (method, path pattern, handler name, needs a token)
ROUTES: list[tuple[str, str, str, bool]] = [
    ("GET", "/", "index", False),
    ("GET", API + "/health", "health", False),
    ("POST", API + "/users", "create_user", False),  # admin key header, see docs/API.md
    ("POST", API + "/login", "login", False),
    ("POST", API + "/logout", "logout", True),
    ("GET", API + "/me", "me", True),
    ("GET", API + "/status", "status", True),
    ("POST", API + "/chat", "chat", True),
    ("GET", API + "/conversations", "conv_list", True),
    ("POST", API + "/conversations", "conv_new", True),
    ("GET", API + "/conversations/" + HEX32, "conv_get", True),
    ("DELETE", API + "/conversations/" + HEX32, "conv_delete", True),
    ("GET", API + "/tasks/" + HEX32 + "/plan", "plan", True),
    ("GET", API + "/memory", "memory", True),
    ("DELETE", API + "/memory/" + INT, "forget", True),
    ("GET", API + "/approvals", "approvals", True),
    ("POST", API + "/approvals/" + INT, "decide", True),
    ("GET", API + "/settings", "get_settings", True),
    ("PUT", API + "/settings", "put_settings", True),
    ("POST", API + "/tasks", "task_create", True),
    ("GET", API + "/tasks", "task_list", True),
    ("GET", API + "/tasks/" + HEX32, "task_get", True),
    ("POST", API + "/tasks/" + HEX32 + "/cancel", "task_cancel", True),
    ("POST", API + "/tasks/" + HEX32 + "/decide", "task_decide", True),
    ("POST", API + "/tasks/stop", "task_stop_mine", True),
    ("GET", API + "/audit/summary", "audit_summary", True),
    ("GET", API + "/policy", "policy", True),
    ("GET", API + "/credit", "credit", True),
    ("GET", API + "/admin/bans", "admin_bans", False),  # admin key header; see docs/API.md
    ("POST", API + "/admin/quarantine-auth-log", "admin_quarantine", False),  # admin key only; see docs/API.md
    ("POST", API + "/admin/unban", "admin_unban", False),  # admin key header; see docs/API.md
    ("GET", API + "/kill-switch", "kill_get", True),
    ("PUT", API + "/kill-switch", "kill_put", True),
]
COMPILED = [(m, re.compile(p + "$"), name, auth) for m, p, name, auth in ROUTES]


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _hostname(header: str) -> str:
    try:
        return (urlsplit("//" + header).hostname or "").lower()
    except ValueError:
        return ""


class Handler(BaseHTTPRequestHandler):
    server_version = "Mahiki"
    protocol_version = "HTTP/1.1"
    timeout = 10  # seconds: a stalled client or TLS handshake cannot hold a thread forever

    def handle(self) -> None:
        """One request per connection. A connection that sends no request line within IDLE_REQUEST_S is closed,
        so idle sockets cannot hold the connection slots. The whole request must then finish within 3 x the read
        timeout (a slow drip of headers or body used to hold the thread past any limit)."""
        self._idle = threading.Timer(IDLE_REQUEST_S, self._expire)
        self._idle.daemon = True
        self._idle.start()
        self._deadline = threading.Timer(3 * self.timeout, self._expire)  # 30 s in production
        self._deadline.daemon = True
        self._deadline.start()
        try:
            super().handle()
        finally:
            self._cancel_idle()
            self._cancel_deadline()

    def _expire(self) -> None:
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def _cancel_deadline(self) -> None:
        timer = getattr(self, "_deadline", None)
        if timer is not None:
            timer.cancel()
            self._deadline = None

    def _cancel_idle(self) -> None:
        timer = getattr(self, "_idle", None)
        if timer is not None:
            timer.cancel()
            self._idle = None

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Errors the base class answers itself (unknown method, bad request line) are counted too."""
        self.close_connection = True
        self.server.guard.refused(self._addr(), code)  # type: ignore[attr-defined]
        super().send_error(code, message, explain)

    def parse_request(self) -> bool:
        """Every request is rate limited here, before its method is looked at, so an unknown method is counted too."""
        if not super().parse_request():
            return False
        self._cancel_idle()  # the request line and headers arrived in time
        self._src_ip = self._source()
        refusal = self.server.guard.admit(self._addr())  # type: ignore[attr-defined]
        if refusal is not None and not (self._admin_key_given() or self._signed_in()):
            self._send_error(429, refusal)
            return False
        return True

    def _source(self) -> str:
        """The address the rules apply to. X-Forwarded-For is read only when the direct peer is a listed proxy
        (MAHIKI_TRUSTED_PROXIES), and then the rightmost address that is not a proxy is taken. Off by default."""
        peer = self.client_address[0]
        trusted = getattr(self.server, "trusted_proxies", frozenset())  # type: ignore[attr-defined]
        if peer not in trusted:
            return peer
        hops = [h.strip() for line in (self.headers.get_all("X-Forwarded-For") or []) for h in line.split(",")]
        for hop in reversed(hops):
            try:
                ipaddress.ip_address(hop)
            except ValueError:
                return peer
            if hop not in trusted:
                return hop
        return peer

    def _addr(self) -> str:
        return getattr(self, "_src_ip", None) or self.client_address[0]

    def log_message(self, format: str, *args: Any) -> None:  # quiet: no request content in logs
        return

    @property
    def service(self) -> Service:
        return self.server.service  # type: ignore[attr-defined]

    # --- responses ------------------------------------------------------

    def _send_json(self, status: int, obj: Any) -> None:
        self.server.guard.refused(self._addr(), status)  # type: ignore[attr-defined]
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: int, message: str) -> None:
        self.close_connection = True
        self._send_json(status, {"error": message})

    # --- request parsing ------------------------------------------------

    def _host_ok(self) -> bool:
        allowed = self.server.allowed_hosts  # type: ignore[attr-defined]
        return _hostname(self.headers.get("Host") or "") in allowed

    def _framing_ok(self, method: str) -> bool:
        """One request per connection, and only plain Content-Length framing. Anything that could leave
        bytes behind for a second request (duplicate or odd lengths, chunked bodies) is refused. Every
        connection closes after its one answer, so a body nobody reads is never run as a second request."""
        self.close_connection = True
        if self.headers.get_all("Transfer-Encoding") is not None:
            return False
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1 or any(not (v.strip().isdigit() and v.strip().isascii()) for v in lengths):
            return False
        return True  # a body on a method that takes none is never read: the connection closes after it

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if length > MAX_BODY:
            raise ApiError(413, "body too large")
        try:
            raw = self.rfile.read(length) if length > 0 else b""
        except OSError:  # timed out or cut off while waiting for the body
            raw = None
        if raw is None or len(raw) != length:  # a short body is never treated as an empty one (U01)
            self.server.guard.refused(self._addr(), 408)  # type: ignore[attr-defined]
            raise ApiError(408, "request body not received in time")
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):  # too deep or not JSON: a plain refusal, never a 500
            raise ApiError(400, "bad json") from None
        if not _plain_text(body):
            raise ApiError(400, "bad json")
        if not isinstance(body, dict):
            raise ApiError(400, "expected an object")
        return body

    def _bearer(self) -> str | None:
        value = self.headers.get("Authorization") or ""
        return value[7:].strip() if value.startswith("Bearer ") else None

    # --- dispatch -------------------------------------------------------

    def _signed_in(self) -> bool:
        """A valid session token gets through a ban: a banned address that is also a family member's
        network must not lock that member out. Nobody can hold a valid token without logging in."""
        return self.service.user_for_token(self._bearer()) is not None

    def _admin_key_given(self) -> bool:
        admin = self.server.admin_key  # type: ignore[attr-defined]
        given = self.headers.get("X-Admin-Key") or ""
        return bool(admin) and hmac.compare_digest(_digest(given), _digest(admin))

    def _dispatch(self, method: str) -> None:
        try:
            if not self._framing_ok(method):
                return self._send_error(400, "bad request framing")
            if not self._host_ok():
                return self._send_error(403, "bad host")
            gate = self.server.entry_passphrase  # type: ignore[attr-defined]
            if gate is not None and urlsplit(self.path).path.rstrip("/") not in entry_gate.OPEN_PATHS:
                limiter = self.server.entry_limiter  # type: ignore[attr-defined]
                address = self._addr()
                # While an address is locked, right and wrong guesses alike are refused. A valid session or the
                # admin key still gets through, so the owner is never shut out.
                # Every request needs the passphrase, a session included. Only while the address is locked does a
                # valid session get through without it, so the owner is never shut out by someone else's guesses.
                if not self._admin_key_given():
                    if limiter.locked(address):  # right and wrong guesses both refused while locked
                        if not self._signed_in():
                            return self._send_error(429, "too many wrong passphrases from this address; wait")
                    elif not entry_gate.matches(self.headers.get(entry_gate.HEADER), gate):
                        for kind, fields in limiter.failed(address):
                            self.service.security_event(kind, fields)
                        return self._send_error(401, "entry passphrase needed")
            path = urlsplit(self.path).path
            if len(path) > 1:
                path = path.rstrip("/")
            match = None
            path_exists = False
            for m, rx, name, auth in COMPILED:
                found = rx.match(path)
                if found:
                    path_exists = True
                    if m == method:
                        match = (name, auth, found)
                        break
            if match is None:
                return self._send_error(405 if path_exists else 404, "not found")
            name, needs_token, found = match
            if method != "GET" and self.headers.get("X-Requested-With") != "mahiki":
                return self._send_error(403, "missing header")
            body = self._body() if method in ("POST", "PUT") else {}
            self.server.mark_parsed()  # type: ignore[attr-defined]  # headers and body are in: no longer evictable (U01)
            self._cancel_deadline()  # the request is read; a slow model answer is not cut off by the deadline
            user = None
            if needs_token:
                user = self.service.user_for_token(self._bearer())
                if user is None:
                    return self._send_error(401, "log in first")
            status, payload = getattr(self, "_h_" + name)(user, body, found)
            self._send_json(status, payload)
        except ApiError as exc:
            self._send_error(exc.status, exc.message)
        except (JournalBroken, ChainBroken):  # a log failed its check: refuse, never answer 500 (docs/SECURITY.md)
            self._send_error(503, "paused: a log failed its check; the owner must recover it (see docs/SECURITY.md)")
        except Exception:  # never leak internals; the message says only what kind of failure it was
            self._send_error(500, "internal error")

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:  # no route uses PATCH; _dispatch answers 405 for known paths
        self._dispatch("PATCH")

    def do_OPTIONS(self) -> None:  # counted and rate limited like every other method; no route allows it
        self._dispatch("OPTIONS")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    # --- handlers: each returns (status, payload) -----------------------

    def _h_index(self, user, body, found):
        return 200, {"server": "mahiki", "api": "v1", "docs": "docs/API.md"}

    def _h_health(self, user, body, found):
        return 200, {"ok": True, "api": "v1", "server": "mahiki"}

    def _check_admin_key(self, refusal: str) -> None:
        """Admin key check. The correct key is always accepted; wrong keys are limited per address."""
        gate = self.server.admin_gate  # type: ignore[attr-defined]
        address = self._addr()
        admin = self.server.admin_key  # type: ignore[attr-defined]
        given = self.headers.get("X-Admin-Key") or ""
        if admin and hmac.compare_digest(_digest(given), _digest(admin)):
            gate.succeeded(address)
            return
        if gate.locked(address):
            raise ApiError(429, "too many admin attempts from this address; wait and try again")
        gate.failed(address)
        self.service.security_event("admin_key_wrong", {"address": address, "reason": "wrong admin key"})
        raise ApiError(403, refusal)

    def _h_create_user(self, user, body, found):
        # Off unless the server was started with an admin key. The same answer for every name,
        # so the route cannot be used to find out which names exist.
        self._check_admin_key("user creation needs the admin key")
        return 201, self.service.create_user(body.get("name"))

    def _h_admin_bans(self, user, body, found):
        self._check_admin_key("admin key needed")
        return 200, {"bans": self.server.guard.bans()}  # type: ignore[attr-defined]

    def _h_admin_quarantine(self, user, body, found):
        self._check_admin_key("admin key needed")
        return 200, self.service.quarantine_auth_log()

    def _h_admin_unban(self, user, body, found):
        self._check_admin_key("admin key needed")
        address = body.get("address")
        if not isinstance(address, str) or not address or len(address) > 64:
            raise ApiError(400, "address must be a text address")
        return 200, {"unbanned": self.server.guard.unban(address)}  # type: ignore[attr-defined]

    def _h_login(self, user, body, found):
        return 200, self.service.login(body.get("name"), body.get("key"), self._addr())

    def _h_logout(self, user, body, found):
        self.service.logout(self._bearer())
        return 200, {"ok": True}

    def _h_status(self, user, body, found):
        return 200, {**self.service.status(), "version": __version__,
                     "safe_mode": self.service.safe_mode_status()["engaged"]}

    def _h_credit(self, user, body, found):
        return 200, self.service.credit_view(user)

    def _h_policy(self, user, body, found):
        return 200, self.service.policy_view(user)

    def _h_me(self, user, body, found):
        return 200, {"user": {"id": user.id, "name": user.name}}

    def _h_chat(self, user, body, found):
        conversation = body.get("conversation")
        if conversation is not None and (not isinstance(conversation, str) or not HEX32_RE.fullmatch(conversation)):
            raise ApiError(400, "conversation must be a conversation id")
        return 200, self.service.chat(user, body.get("message"), conversation)

    def _h_conv_list(self, user, body, found):
        return 200, {"conversations": self.service.list_conversations(user)}

    def _h_conv_new(self, user, body, found):
        return 201, self.service.new_conversation(user)

    def _h_conv_get(self, user, body, found):
        conv = self.service.get_conversation(user, found.group(1))
        if conv is None:
            raise ApiError(404, "no such conversation")
        return 200, conv

    def _h_conv_delete(self, user, body, found):
        if not self.service.delete_conversation(user, found.group(1)):
            raise ApiError(404, "no such conversation")
        return 200, {"ok": True}

    def _h_plan(self, user, body, found):
        plan = self.service.plan(user, found.group(1))
        if plan is None:
            raise ApiError(404, "no such task")
        return 200, {"plan": plan}

    def _h_memory(self, user, body, found):
        return 200, {"facts": self.service.facts(user)}

    def _h_forget(self, user, body, found):
        if not self.service.forget(user, int(found.group(1))):
            raise ApiError(404, "no such fact")
        return 200, {"ok": True}

    def _h_approvals(self, user, body, found):
        return 200, {"pending": self.service.approvals(user)}

    def _h_decide(self, user, body, found):
        decision = body.get("decision")
        if decision not in ("approve", "deny"):
            raise ApiError(400, "decision must be approve or deny")
        if decision == "approve":  # approving needs the key again, not just the session
            self.service.step_up(user, body.get("key"))
        if not self.service.decide(user, int(found.group(1)), decision == "approve", _action_hash(body)):
            raise ApiError(404, "no such pending request")
        return 200, {"ok": True}

    def _h_get_settings(self, user, body, found):
        return 200, self.service.get_settings(user)

    def _h_put_settings(self, user, body, found):
        return 200, self.service.put_settings(user, body)

    def _h_task_create(self, user, body, found):
        return 201, self.service.create_task(user, body)

    def _h_task_list(self, user, body, found):
        return 200, {"tasks": self.service.list_tasks(user)}

    def _h_task_get(self, user, body, found):
        task = self.service.get_task(user, found.group(1))
        if task is None:
            raise ApiError(404, "no such task")
        return 200, task

    def _h_task_cancel(self, user, body, found):
        if not self.service.cancel_task(user, found.group(1)):
            raise ApiError(404, "no such active task")
        return 200, {"ok": True}

    def _h_task_decide(self, user, body, found):
        decision = body.get("decision")
        if decision not in ("approve", "deny"):
            raise ApiError(400, "decision must be approve or deny")
        if decision == "approve":  # approving needs the key again, not just the session
            self.service.step_up(user, body.get("key"))
        if not self.service.decide_task(user, found.group(1), decision == "approve", _action_hash(body)):
            raise ApiError(404, "no such task waiting for approval")
        return 200, {"ok": True}

    def _h_task_stop_mine(self, user, body, found):
        # Stops only the caller's own active tasks. Other users' tasks are not touched.
        return 200, {"stopped": self.service.stop_my_tasks(user)}

    def _h_audit_summary(self, user, body, found):
        return 200, route_contract(self.service.audit_summary(user))

    def _h_kill_get(self, user, body, found):
        return 200, self.service.kill_status()

    def _h_kill_put(self, user, body, found):
        # The global switch needs the admin key, the same gate as user creation. Signed-in users cannot use it.
        self._check_admin_key("the global kill switch needs the admin key")
        engaged = body.get("engaged")
        if not isinstance(engaged, bool):
            raise ApiError(400, "engaged must be true or false")
        return 200, self.service.kill_set_global(engaged, "admin key")


HASH_RE = re.compile(r"[0-9a-f]{64}")


def _action_hash(body: dict[str, Any]) -> str | None:
    """The action_hash the owner approved (the hash of the action text they were shown), or None."""
    value = body.get("action_hash")
    if value is None:
        return None
    if not isinstance(value, str) or not HASH_RE.fullmatch(value):
        raise ApiError(400, "action_hash must be the 64-character hex SHA-256 of the action")
    return value


def _plain_text(value: Any, depth: int = 0) -> bool:
    """False when any string holds a lone surrogate (valid JSON escape, not valid text) or nests too deep."""
    if depth > 32:
        return False
    if isinstance(value, str):
        return not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)
    if isinstance(value, list):
        return all(_plain_text(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return all(_plain_text(k, depth + 1) and _plain_text(v, depth + 1) for k, v in value.items())
    return True


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


MIN_ADMIN_KEY_CHARS = 20
ADMIN_MAX_FAILS = 5
ADMIN_FAIL_WINDOW_S = 10 * 60
ADMIN_LOCK_S = 15 * 60
ADMIN_MAX_ADDRESSES = 10_000


class AdminGate:
    """Limits wrong admin-key attempts, per source address. Five wrong tries from one address lock
    that address for 15 minutes. Other addresses are not affected.

    The correct key is always accepted, even from a locked address, so a lock can never stop the
    owner from turning the kill switch on. A lock only refuses wrong guesses. A table full of
    locked addresses refuses new addresses (fail closed) until a lock expires.
    """

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._recs: dict[str, list[float]] = {}  # address -> [wrong count, window start, locked until]

    def locked(self, address: str = "local") -> bool:
        with self._lock:
            now = self.clock()
            rec = self._recs.get(address)
            if rec is None:
                return len(self._recs) >= ADMIN_MAX_ADDRESSES  # fail closed when the table is full
            return rec[2] > now

    def failed(self, address: str = "local") -> None:
        with self._lock:
            now = self.clock()
            rec = self._recs.get(address)
            if rec is None:
                if len(self._recs) >= ADMIN_MAX_ADDRESSES:
                    self._sweep(now)
                if len(self._recs) >= ADMIN_MAX_ADDRESSES:
                    return  # full of locked addresses: the next check still refuses new ones
                rec = [0, now, 0.0]
            elif now - rec[1] > ADMIN_FAIL_WINDOW_S:
                rec = [0, now, 0.0]
            rec[0] += 1
            if rec[0] >= ADMIN_MAX_FAILS:
                rec = [0, now, now + ADMIN_LOCK_S]
            self._recs[address] = rec

    def succeeded(self, address: str = "local") -> None:
        with self._lock:
            self._recs.pop(address, None)

    def _sweep(self, now: float) -> None:
        for address in [a for a, r in self._recs.items() if r[2] <= now and now - r[1] > ADMIN_FAIL_WINDOW_S]:
            del self._recs[address]


MAX_CONNECTIONS = 20  # open connections per address (loopback: 200, since a local proxy shares one address)
MAX_CONNECTIONS_LOOPBACK = 200
MAX_CONNECTIONS_TOTAL = 200  # all addresses together: many addresses cannot exhaust the threads either
MAX_CONNECTIONS_OUTSIDE = 180  # of the total, 20 slots are kept for the owner's own machine (loopback)
IDLE_REQUEST_S = 5.0  # a connection must send its request line and headers within this, or it is closed
REQUEST_DEADLINE_S = 30.0  # the whole request, headers and body, must arrive within this


_ENTRY_IDS = itertools.count(1)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._conn_lock = threading.Lock()
        self._conns: dict[str, int] = {}
        self._total = 0
        self._outside = 0  # connections from addresses other than loopback
        self._waiting: dict[int, dict[str, Any]] = {}  # connections that have not yet sent a request line
        self._local = threading.local()

    def _release_locked(self, entry: dict[str, Any]) -> None:
        if entry["released"]:
            return
        entry["released"] = True
        self._waiting.pop(entry["id"], None)
        self._total -= 1
        if entry["outside"]:
            self._outside -= 1
        left = self._conns.get(entry["address"], 1) - 1
        if left <= 0:
            self._conns.pop(entry["address"], None)
        else:
            self._conns[entry["address"]] = left

    def process_request(self, request: Any, client_address: Any) -> None:
        """One thread per connection. When a cap is full, the arrival evicts the oldest connection from an outside
        address that has not yet sent its request line (it is closed, not answered). A same-address cap evicts from
        that address only. Loopback (the owner) keeps 20 slots: outside addresses stop at MAX_CONNECTIONS_OUTSIDE.
        Nothing is evicted that has already sent a request (S07)."""
        address = client_address[0]
        outside = address not in LOOPBACK_NAMES
        cap = MAX_CONNECTIONS_LOOPBACK if not outside else MAX_CONNECTIONS
        with self._conn_lock:
            per_address_full = self._conns.get(address, 0) >= cap
            total_full = self._total >= MAX_CONNECTIONS_TOTAL or (outside and self._outside >= MAX_CONNECTIONS_OUTSIDE)
            if per_address_full or total_full:
                pool = [e for e in self._waiting.values()
                        if (e["address"] == address if per_address_full else e["outside"])]
                if not pool:
                    self.shutdown_request(request)
                    return
                victim = min(pool, key=lambda e: e["since"])
                self._release_locked(victim)
                with contextlib.suppress(OSError):
                    victim["request"].shutdown(socket.SHUT_RDWR)
            entry = {"id": next(_ENTRY_IDS), "address": address, "outside": outside,
                     "since": time.monotonic(), "request": request, "released": False}
            self._waiting[entry["id"]] = entry
            self._conns[address] = self._conns.get(address, 0) + 1
            self._total += 1
            if outside:
                self._outside += 1
        thread = threading.Thread(target=self._serve_one, args=(request, client_address, entry), daemon=True)
        thread.start()

    def mark_parsed(self) -> None:
        """Called by the handler once the headers and body are read: only then is the connection no longer evictable."""
        entry = getattr(self._local, "entry", None)
        if entry is not None:
            with self._conn_lock:
                self._waiting.pop(entry["id"], None)

    def _serve_one(self, request: Any, client_address: Any, entry: dict[str, Any]) -> None:
        self._local.entry = entry
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            with self._conn_lock:
                self._release_locked(entry)


PLAIN_WARNING = (
    "WARNING: serving PLAIN HTTP on {host}. Anyone on that network can read passwords, keys and\n"
    "         chat text in transit. Use --tls-cert and --tls-key, or only use a network you trust."
)


def plain_http_warning(host: str, tls: bool) -> str | None:
    """The loud line to print at startup, or None when nothing needs saying."""
    if is_loopback(host) or tls:
        return None
    return PLAIN_WARNING.format(host=host)


def make_server(service: Service, host: str = "127.0.0.1", port: int = 8765,
                tls: tuple[str, str] | None = None, accept_plain_http: bool = False,
                admin_key: str | None = None, entry_passphrase: str | None = None,
                trusted_proxies: frozenset[str] | None = None) -> ThreadingHTTPServer:
    """Local by default. Another address needs TLS (cert, key) or accept_plain_http=True.

    admin_key enables creating users over HTTP (POST /users with X-Admin-Key). None means it is off.
    A set admin key must be at least MIN_ADMIN_KEY_CHARS characters, or the server refuses to start.
    """
    if admin_key is not None and len(admin_key) < MIN_ADMIN_KEY_CHARS:
        raise ValueError(f"the admin key must be at least {MIN_ADMIN_KEY_CHARS} characters")
    if not is_loopback(host) and tls is None and not accept_plain_http:
        raise ValueError(
            "binding to a non-loopback address needs TLS (tls_cert and tls_key) "
            "or accept_plain_http=True"
        )
    if tls is not None:
        cert, key = tls
        for path in (cert, key):
            if not os.path.isfile(path):
                raise ValueError(f"TLS file not found: {path}")
    server = _Server((host, port), Handler)
    if tls is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=tls[0], keyfile=tls[1])
        # Handshake happens in the request thread, not in accept(), so one slow client cannot stall the server.
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.service = service  # type: ignore[attr-defined]
    allowed = set(LOOPBACK_NAMES)
    if not is_loopback(host):
        allowed.add(host.lower())
    server.allowed_hosts = allowed  # type: ignore[attr-defined]
    server.admin_key = admin_key  # type: ignore[attr-defined]
    server.admin_gate = AdminGate()  # type: ignore[attr-defined]
    server.guard = Guard(on_event=service.security_event,  # type: ignore[attr-defined]
                         store=getattr(service, "ban_store", None))
    if entry_passphrase is not None:
        entry_gate.check_strength(entry_passphrase)  # refuses a weak value before the server starts
    server.entry_passphrase = entry_passphrase  # type: ignore[attr-defined]
    server.entry_limiter = entry_gate.EntryLimiter()  # type: ignore[attr-defined]
    server.trusted_proxies = frozenset(trusted_proxies or ())  # type: ignore[attr-defined]
    return server
