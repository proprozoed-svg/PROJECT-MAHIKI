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
import hmac
import ipaddress
import itertools
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
from collections import Counter, OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .admin_key import digest
from .audit_summary import route_contract
from . import entry_gate
from .defence import LOOPBACK, PROBE_STATUSES, Guard
from .chainlog import ChainBroken
from .journal import JournalError
from .service import ApiError, Service
from .workspace import UserGone, WorkspaceUnreadable

API = "/api/v1"


class RawBody:
    """A handler result sent as-is (used by the export download), not as JSON."""

    def __init__(self, body: bytes, content_type: str, filename: str) -> None:
        self.body = body
        self.content_type = content_type
        self.filename = filename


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
    ("GET", API + "/admin/users", "admin_users", False),  # admin key header, see docs/API.md
    ("POST", API + "/admin/users/disable", "admin_disable", False),
    ("POST", API + "/admin/users/enable", "admin_enable", False),
    ("POST", API + "/admin/users/delete", "admin_delete", False),
    ("POST", API + "/tasks", "task_create", True),
    ("GET", API + "/tasks", "task_list", True),
    ("GET", API + "/tasks/" + HEX32, "task_get", True),
    ("POST", API + "/tasks/" + HEX32 + "/cancel", "task_cancel", True),
    ("POST", API + "/tasks/" + HEX32 + "/decide", "task_decide", True),
    ("POST", API + "/tasks/stop", "task_stop_mine", True),
    ("GET", API + "/kill-switch", "kill_get", True),
    ("GET", API + "/notify/contacts", "notify_contacts", True),
    ("PUT", API + "/kill-switch", "kill_put", False),  # the admin key is the gate, not a session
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
    ("GET", API + "/policy", "policy", True),
    ("GET", API + "/audit/summary", "audit_summary", True),
    ("POST", API + "/approvals/" + INT, "decide", True),
    ("GET", API + "/settings", "get_settings", True),
    ("PUT", API + "/settings", "put_settings", True),
    ("GET", API + "/credit", "credit", True),
    ("POST", API + "/export", "export", True),
    ("GET", API + "/admin/bans", "admin_bans", False),  # admin key header; see docs/API.md
    ("POST", API + "/admin/quarantine-auth-log", "admin_quarantine", False),
    ("POST", API + "/admin/unban", "admin_unban", False),  # admin key header; see docs/API.md
]
COMPILED = [(m, re.compile(p + "$"), name, auth) for m, p, name, auth in ROUTES]


def parse_trusted_proxies(values) -> frozenset[str]:
    """Normalise a list of proxy IP addresses. An invalid address is an error, not ignored."""
    out = set()
    for value in values:
        try:
            out.add(str(ipaddress.ip_address(str(value).strip())))
        except ValueError:
            raise ValueError(f"not an IP address: {value!r}") from None
    return frozenset(out)


def source_address(connection_ip: str, forwarded_for: str | None, trusted: frozenset[str]) -> str:
    """The address to limit by. X-Forwarded-For is read only when the connection comes from a
    trusted proxy. Walk it from the right, skipping trusted proxies: the first other address is the
    client. Anything unreadable falls back to the connection's own address, so a spoofed header from
    an untrusted address changes nothing.
    """
    if not forwarded_for or connection_ip not in trusted:
        return connection_ip
    for hop in reversed([h.strip() for h in forwarded_for.split(",")]):
        try:
            ip = str(ipaddress.ip_address(hop))
        except ValueError:
            return connection_ip
        if ip not in trusted:
            return ip
    return connection_ip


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
    _deadline: threading.Timer | None = None
    _served = False  # has this connection had a request before?

    def handle_one_request(self) -> None:
        """The first request line and headers must arrive within IDLE_REQUEST_S, and each request, headers and
        body, whole within three timeouts (30 s). A slow drip that stays under the read timeout would otherwise
        hold its thread for as long as it likes."""
        whole = 3 * self.timeout
        self._start_deadline(whole if self._served else min(IDLE_REQUEST_S, whole))
        self._served = True
        self.server.mark_waiting(True)  # type: ignore[attr-defined]
        try:
            super().handle_one_request()
        finally:
            self._cancel_deadline()

    def _start_deadline(self, seconds: float) -> None:
        self._cancel_deadline()
        self._deadline = threading.Timer(seconds, self._expire)
        self._deadline.daemon = True
        self._deadline.start()

    def _expire(self) -> None:
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def _cancel_deadline(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()
            self._deadline = None

    def parse_request(self) -> bool:
        """Every request is counted here, before its method is looked at, so an unknown method counts too."""
        if not super().parse_request():
            return False
        if self.server.gave_way():  # type: ignore[attr-defined]
            self.close_connection = True  # cut off to make room: what arrived is not a whole request
            return False
        self._start_deadline(3 * self.timeout)  # now the body
        guard = self.server.guard  # type: ignore[attr-defined]
        refusal, device = guard.admit(self._source()), self._registered_device()
        own_machine = guard.key_for(self._source()) in guard.exempt
        if device is not None and not own_machine and not self._signed_in():
            # A registered device passes the ban on its network, but with no login it has the same limit of its own,
            # so a lost device's key cannot send without end.
            refusal = guard.admit(self._device_name(device))
        if refusal is not None and not (self._admin_key_given() or self._signed_in()):
            self._send_error(429, refusal)
            return False
        return True

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Errors that the base class answers itself (unknown method, bad request line) are counted too."""
        self.close_connection = True
        self.server.guard.refused(self._source(), int(code))  # type: ignore[attr-defined]
        super().send_error(code, message, explain)

    def log_message(self, format: str, *args: Any) -> None:  # quiet: no request content in logs
        return

    @property
    def service(self) -> Service:
        return self.server.service  # type: ignore[attr-defined]

    # --- responses ------------------------------------------------------

    def _send_json(self, status: int, obj: Any) -> None:
        if status in PROBE_STATUSES and not self._known_device():
            self.server.guard.refused(self._source(), status)  # type: ignore[attr-defined]
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_raw(self, status: int, raw: "RawBody") -> None:
        self.send_response(status)
        self.send_header("Content-Type", raw.content_type)
        self.send_header("Content-Length", str(len(raw.body)))
        self.send_header("Content-Disposition", f'attachment; filename="{raw.filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw.body)

    def _send_error(self, status: int, message: str) -> None:
        self.close_connection = True
        self._send_json(status, {"error": message})

    # --- request parsing ------------------------------------------------

    def _host_ok(self) -> bool:
        allowed = self.server.allowed_hosts  # type: ignore[attr-defined]
        raw = self.headers.get("Host") or ""
        if any(c in raw for c in "@/\\ \t"):  # user-info, paths and spaces never belong in a Host name
            return False
        return _hostname(raw) in allowed

    def _read_raw(self) -> bytes:
        """The request body, read on every method so that no body bytes are left on the connection
        to be parsed as a second request. Chunked bodies and conflicting lengths are refused; every
        error answer closes the connection (see _send_error)."""
        if self.headers.get("Transfer-Encoding") is not None:
            raise ApiError(501, "transfer-coded bodies are not supported")
        values = {v.strip() for v in (self.headers.get_all("Content-Length") or [])}
        if len(values) > 1:
            raise ApiError(400, "bad Content-Length")
        try:
            length = int(values.pop()) if values else 0
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if length < 0:
            raise ApiError(400, "bad Content-Length")
        if length > MAX_BODY:
            raise ApiError(413, "body too large")
        if length == 0:
            return b""
        try:
            raw = self.rfile.read(length)
        except OSError:  # timed out or cut off while waiting for the body
            raw = None
        if raw is None or len(raw) != length:  # a short body is never treated as an empty or complete one
            raise ApiError(408, "request body not received in time")
        return raw

    @staticmethod
    def _parse(raw: bytes) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):  # too deep, or not JSON: a plain refusal, never a 500
            raise ApiError(400, "bad json") from None
        if not _plain_text(body):
            raise ApiError(400, "bad json")
        if not isinstance(body, dict):
            raise ApiError(400, "expected an object")
        return body

    _device: dict | None = None  # the registered device making this request, set by _dispatch

    def _bearer(self) -> str | None:
        value = self.headers.get("Authorization") or ""
        return value[7:].strip() if value.startswith("Bearer ") else None

    # --- dispatch -------------------------------------------------------

    def _signed_in(self) -> bool:
        """A live session gets through a ban, so a family member who shares a banned network is not shut out."""
        return self.service.user_for_token(self._bearer()) is not None

    def _known_device(self) -> bool:
        """A registered device is not a stranger probing. Its app keeps asking after a session ends, and those
        refusals must not ban the whole home network, or stop that person from logging in again. Guessing from
        it is still limited: names, approvals, the entry passphrase and the admin key each have their own lock."""
        return self._registered_device() is not None

    def _registered_device(self) -> dict | None:
        return self.service.device_for_key(self.headers.get("X-Device-Key"))

    @staticmethod
    def _device_name(device: dict) -> str:
        """What a device is counted under, instead of the address that it shares with others."""
        return "device:" + device["id"][:12]

    def _admin_key_given(self) -> bool:
        """The admin key in force now: after a rotation the old one no longer passes a ban or the entry gate."""
        expected = self._admin_digest()
        return bool(expected) and hmac.compare_digest(digest(self.headers.get("X-Admin-Key") or ""), expected)

    def _entry_refusal(self) -> tuple[int, str] | None:
        """The entry passphrase, when the server has one. A session needs it as well. While an address is locked
        for wrong guesses, right and wrong ones are refused alike, and only a live session or the admin key passes."""
        gate = self.server.entry_passphrase  # type: ignore[attr-defined]
        if gate is None or urlsplit(self.path).path.rstrip("/") in entry_gate.OPEN_PATHS or self._admin_key_given():
            return None
        limiter, device = self.server.entry_limiter, self._registered_device()  # type: ignore[attr-defined]
        # A registered device has its own count of wrong guesses: a stranger on the same network cannot lock it out.
        address = self._source() if device is None else self._device_name(device)
        if limiter.locked(address):
            return None if self._signed_in() else (429, "too many wrong passphrases from this address; wait")
        if entry_gate.matches(self.headers.get(entry_gate.HEADER), gate):
            return None
        for kind, fields in limiter.failed(address):
            self.service.security_event(kind, fields)
        return 401, "entry passphrase needed"

    def _dispatch(self, method: str) -> None:
        try:
            raw = self._read_raw()  # read first, so an unread body never reaches the next request
            self._cancel_deadline()  # the request is read: a slow model answer is not cut off
            self.server.mark_waiting(False)  # type: ignore[attr-defined]
            if len(self.headers.get_all("Host") or []) > 1:
                return self._send_error(400, "one Host header only")  # two Host lines: refuse, do not pick one
            if not self._host_ok():
                return self._send_error(403, "bad host")
            refusal = self._entry_refusal()
            if refusal is not None:
                return self._send_error(*refusal)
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
            body = self._parse(raw) if method in ("POST", "PUT") else {}
            # Every route except the two public ones needs a registered device key, and a slot under
            # the device limit. The slot is held while the request runs.
            device = None
            admitted = False
            answered = False
            if name not in PUBLIC_ROUTES:
                self.service.sweep_revoked_devices()  # a revoke from the command line takes effect now
                device = self.service.device_for_key(self.headers.get("X-Device-Key"))
                if device is None:
                    return self._send_error(401, "this device is not registered")
            try:
                self._device = device
                user = None
                if needs_token:
                    user = self.service.user_for_token(self._bearer())
                    if user is None:
                        return self._send_error(401, "log in first")  # a bad token holds no slot
                    if device is not None and user.id != device["user_id"]:
                        return self._send_error(403, "this device belongs to another account")
                if device is not None:
                    # A slot is taken only once the request is known to be from a live session, or is a
                    # login attempt (which holds it only if it succeeds). A device key alone holds nothing.
                    self.service.admit_device(device)
                    admitted = True
                status, payload = getattr(self, "_h_" + name)(user, body, found)
                answered = True
                if isinstance(payload, RawBody):
                    self._send_raw(status, payload)
                else:
                    self._send_json(status, payload)
            finally:
                if admitted:
                    self.service.release_device(device["id"])
                    if not answered and not needs_token:
                        self.service.forget_device_slot(device["id"])  # a failed login frees its slot
        except ApiError as exc:
            self._send_error(exc.status, exc.message)
        except UserGone:  # deleted while this request was on its way in
            self._send_error(401, "log in first")
        except WorkspaceUnreadable as exc:
            self._send_error(503, f"your file {exc} cannot be opened. It may be damaged, or from a newer Mahiki. "
                                  "Ask the owner to restore a backup or update the server")
        except TimeoutError:  # a client that stops sending mid-request: say so, and close
            try:
                self._send_error(408, "request timed out")
            except OSError:
                pass
        except (JournalError, ChainBroken):  # a log failed its check: right and wrong keys get this same answer
            self._send_error(503, "paused: a log failed its check, and the owner has to recover it (docs/SECURITY.md)")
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

    def _h_export(self, user, body, found):
        # POST with the key in the body: the key is proven again, and it never goes in a URL or log.
        data, _manifest = self.service.export_user(user, body.get("key"), self.client_address[0])
        return 200, RawBody(data, "application/zip", "mahiki-export.zip")

    def _h_index(self, user, body, found):
        return 200, {"server": "mahiki", "api": "v1", "docs": "docs/API.md"}

    def _h_health(self, user, body, found):
        return 200, {"ok": True, "api": "v1", "server": "mahiki"}

    def _h_create_user(self, user, body, found):
        # Off unless the server was started with an admin key. The same answer for every name,
        # so the route cannot be used to find out which names exist.
        self._check_admin_key("user creation needs the admin key")
        return 201, self.service.create_user(body.get("name"))

    def _admin_digest(self) -> bytes | None:
        """What a valid admin key must match, read on each attempt so a rotation applies at once.
        A stored (rotated) key wins over the admin key from the file or environment. None means admin is off."""
        try:
            stored = self.server.service.admin_keys.stored_digest()  # type: ignore[attr-defined]
        except OSError:
            return b""  # cannot tell: refuse everything
        if stored is not None:
            return stored
        env_key = self.server.admin_key  # type: ignore[attr-defined]
        return digest(env_key) if env_key else None

    def _source(self) -> str:
        # Every X-Forwarded-For line counts, not only the first: a proxy that adds a line must not
        # let the client's own line decide the address.
        headers = getattr(self, "headers", None)  # a broken request line is refused before there are any
        forwarded = ", ".join(headers.get_all("X-Forwarded-For") or []) if headers is not None else None
        return source_address(self.client_address[0], forwarded or None,
                              getattr(self.server, "trusted_proxies", frozenset()))

    def _check_admin_key(self, refusal: str) -> None:
        """The correct key is always accepted; wrong keys are limited per source address."""
        gate = self.server.admin_gate  # type: ignore[attr-defined]
        # The socket peer, never X-Forwarded-For: a client can send any forwarded address it likes.
        address = self.client_address[0]
        expected = self._admin_digest()
        given = digest(self.headers.get("X-Admin-Key") or "")
        if expected and hmac.compare_digest(given, expected):
            gate.succeeded(address)
            return
        if gate.locked(address):
            raise ApiError(429, "too many admin attempts from this address; wait and try again")
        gate.failed(address)
        self.service.security_event("admin_key_wrong", {"address": self._source(), "reason": "wrong admin key"})
        raise ApiError(403, refusal)

    def _h_admin_bans(self, user, body, found):
        self._check_admin_key("the ban list needs the admin key")
        return 200, {"bans": self.server.guard.bans()}  # type: ignore[attr-defined]

    def _h_admin_quarantine(self, user, body, found):
        self._check_admin_key("setting a damaged log aside needs the admin key")
        return 200, self.service.quarantine_logs()

    def _h_admin_unban(self, user, body, found):
        self._check_admin_key("the ban list needs the admin key")
        address = body.get("address")
        if not isinstance(address, str) or not address or len(address) > 64:
            raise ApiError(400, "address must be a text address")
        return 200, {"unbanned": self.server.guard.unban(address)}  # type: ignore[attr-defined]

    def _h_admin_users(self, user, body, found):
        self._check_admin_key("user management needs the admin key")
        return 200, {"users": self.service.list_users()}

    def _h_admin_disable(self, user, body, found):
        self._check_admin_key("user management needs the admin key")
        return 200, self.service.set_user_disabled(body.get("name"), True)

    def _h_admin_enable(self, user, body, found):
        self._check_admin_key("user management needs the admin key")
        return 200, self.service.set_user_disabled(body.get("name"), False)

    def _h_admin_delete(self, user, body, found):
        self._check_admin_key("user management needs the admin key")
        finish = body.get("finish") is True  # finishes a delete that stopped part way
        return 200, self.service.delete_user(body.get("name"), body.get("confirm"), finish=finish)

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
        # Approving needs the key again, not just the session. The service checks it.
        # The HTTP approve routes require the hash of the shown action for tier 2 and 3 (400 without it).
        if not self.service.decide_task(user, found.group(1), decision == "approve", key=body.get("key"),
                                        action_hash=_action_hash(body), require_hash=True, source=self._source()):
            raise ApiError(404, "no such task waiting for approval")
        return 200, {"ok": True}

    def _h_task_stop_mine(self, user, body, found):
        # Stops only the caller's own active tasks. Other users' tasks are not touched.
        return 200, {"stopped": self.service.stop_my_tasks(user)}

    def _h_notify_contacts(self, user, body, found):
        if not self.service.is_notify_owner(user):
            raise ApiError(403, "only the owner can see the family's notification settings")
        return 200, {"contacts": self.service.notify_contacts()}

    def _h_kill_get(self, user, body, found):
        return 200, self.service.kill_status()

    def _h_kill_put(self, user, body, found):
        # The global switch needs the admin key, the same gate as user creation. Signed-in users cannot use it.
        self._check_admin_key("the global kill switch needs the admin key")
        engaged = body.get("engaged")
        if not isinstance(engaged, bool):
            raise ApiError(400, "engaged must be true or false")
        if not engaged:  # turning the switch off is local only: docs/API.md and README say so
            raise ApiError(403, "the kill switch can be turned off only from the server's command line")
        return 200, self.service.kill_set_global(engaged, "admin key")

    def _h_login(self, user, body, found):
        # One attempt at a time per name, delay included, so parallel connections cannot multiply the rate.
        with _login_turn(body.get("name")):
            try:
                return 200, self.service.login(body.get("name"), body.get("key"), self._source(), self._device)
            except ApiError as exc:
                if exc.status in (401, 429):
                    time.sleep(LOGIN_FAIL_DELAY_S)  # a wrong key costs a moment; guessing slows down
                raise

    def _h_logout(self, user, body, found):
        self.service.logout(self._bearer())
        return 200, {"ok": True}

    def _h_status(self, user, body, found):
        payload = {**self.service.status(), "version": __version__,
                   "safe_mode": self.service.safe_mode_status()["engaged"]}
        if self.headers.get("X-Admin-Key"):  # the owner sees which devices are active; others do not
            self._check_admin_key("the device list needs the admin key")
            payload = {**payload, "devices": self.service.active_devices(),
                       "device_limit": self.service.slots.limit}
        return 200, payload

    def _h_credit(self, user, body, found):
        return 200, self.service.credit_view(user)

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
        if not self.service.decide(user, int(found.group(1)), decision == "approve", key=body.get("key"),
                                   action_hash=_action_hash(body), require_hash=True, source=self._source()):
            raise ApiError(404, "no such pending request")
        return 200, {"ok": True}

    def _h_policy(self, user, body, found):
        return 200, self.service.policy_view(user)

    def _h_audit_summary(self, user, body, found):
        return 200, route_contract(self.service.audit_summary(user))

    def _h_get_settings(self, user, body, found):
        return 200, self.service.get_settings(user)

    def _h_put_settings(self, user, body, found):
        return 200, self.service.put_settings(user, body)



HASH_RE = re.compile(r"[0-9a-f]{64}")


def _action_hash(body: dict[str, Any]) -> str | None:
    """The action_hash an approval was sent with, or None. Checked against the waiting action."""
    value = body.get("action_hash")
    if value is None:
        return None
    if not isinstance(value, str) or not HASH_RE.fullmatch(value):
        raise ApiError(400, "action_hash must be the 64-character hex SHA-256 of the action")
    return value


def _plain_text(value: Any, depth: int = 0) -> bool:
    """False when a string holds half a surrogate pair (valid JSON, not valid text) or the value nests too deep."""
    if depth > 32:
        return False
    if isinstance(value, str):
        return not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)
    if isinstance(value, list):
        return all(_plain_text(v, depth + 1) for v in value)
    if isinstance(value, dict):
        return all(_plain_text(k, depth + 1) and _plain_text(v, depth + 1) for k, v in value.items())
    return True


_TURN_LOCKS: dict[str, threading.Lock] = {}
_TURN_GUARD = threading.Lock()
_SHARED_TURN = threading.Lock()  # used when the per-name table is full: slower, never unsafe


def _login_turn(name: object) -> threading.Lock:
    key = str(name).casefold()[:64] if isinstance(name, str) else ""
    with _TURN_GUARD:
        lock = _TURN_LOCKS.get(key)
        if lock is None:
            if len(_TURN_LOCKS) >= 10_000:
                return _SHARED_TURN
            lock = _TURN_LOCKS[key] = threading.Lock()
        return lock


PUBLIC_ROUTES = frozenset({"index", "health"})  # no device key needed: a plain liveness check
LOGIN_FAIL_DELAY_S = 0.25  # added to each failed or locked login answer, outside every lock
MIN_ADMIN_KEY_CHARS = 20
ADMIN_MAX_FAILS = 5
ADMIN_FAIL_WINDOW_S = 10 * 60
ADMIN_LOCK_S = 15 * 60
ADMIN_MAX_ADDRESSES = 10_000
ADMIN_GLOBAL_MAX_FAILS = 30  # wrong admin keys from ALL addresses together, per window
ADMIN_GLOBAL_WINDOW_S = 10 * 60


class AdminGate:
    """Limits wrong admin-key attempts, per source address. Five wrong tries from one address lock
    that address for 15 minutes. Other addresses are not affected.

    The correct key is always accepted, even from a locked address, so a lock can never stop the
    owner from doing admin work. A table full of locked addresses refuses new addresses (fail
    closed) until a lock expires.
    """

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._recs: dict[str, list[float]] = {}  # address -> [wrong count, window start, locked until]
        self._global = [0, 0.0, 0.0]  # [wrong count, window start, locked until], all addresses together

    def locked(self, address: str = "local") -> bool:
        with self._lock:
            now = self.clock()
            if self._global[2] > now:  # a flood from many addresses still gets stopped
                return True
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
            g = self._global
            if now - g[1] > ADMIN_GLOBAL_WINDOW_S:
                g[0], g[1] = 0, now
            g[0] += 1
            if g[0] >= ADMIN_GLOBAL_MAX_FAILS:
                g[0], g[1], g[2] = 0, now, now + ADMIN_LOCK_S

    def succeeded(self, address: str = "local") -> None:
        with self._lock:
            self._recs.pop(address, None)
            self._global[0] = 0  # the right key clears the count; an active global lock still stands

    def _sweep(self, now: float) -> None:
        for address in [a for a, r in self._recs.items() if r[2] <= now and now - r[1] > ADMIN_FAIL_WINDOW_S]:
            del self._recs[address]


MAX_CONNECTIONS = 20  # open connections from one address
MAX_CONNECTIONS_SHARED = 200  # from this machine or a trusted proxy, which many people share
MAX_CONNECTIONS_TOTAL = 200  # on the whole server; each unread request also holds a timer thread
MAX_CONNECTIONS_OUTSIDE = 180  # of the total: the rest is kept for the server's own machine
CROWD = 10  # an address with this many unread requests gives way first when the server is full; a home stays below it
UNFINISHED = 20  # so many connections without one whole request in UNFINISHED_S: gives way before all others
UNFINISHED_S = 60.0
UNFINISHED_KEPT = 4096  # addresses remembered for this; the one that is quiet the longest is forgotten first
IDLE_REQUEST_S = 5.0  # a new connection must send its request line and headers within this


class _Server(ThreadingHTTPServer):
    """One thread per connection, with limits. When a limit is reached, a new connection takes the place of
    one whose request has not fully arrived (see _gives_way), so idle or slow connections cannot shut anyone out. A request
    that is being answered is never cut off for this."""

    daemon_threads = True
    request_queue_size = 128  # with the default of 5, a burst makes new visitors wait a second for a retry
    trusted_proxies: frozenset[str] = frozenset()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._conn_lock = threading.Lock()
        self._conns: dict[str, int] = {}  # address -> open connections
        self._total = self._outside = 0
        self._waiting: dict[int, dict[str, Any]] = {}  # connections whose request has not fully arrived
        self._unfinished: OrderedDict[str, deque[float]] = OrderedDict()  # address -> when its last ones ended
        self._ids = itertools.count(1)
        self._local = threading.local()

    def _release_locked(self, entry: dict[str, Any]) -> None:
        if entry["released"]:
            return
        entry["released"] = True
        if not entry["whole"]:
            times = self._unfinished.setdefault(entry["key"], deque(maxlen=UNFINISHED))
            times.append(time.monotonic())
            self._unfinished.move_to_end(entry["key"])
            if len(self._unfinished) > UNFINISHED_KEPT:
                self._unfinished.popitem(last=False)
        self._waiting.pop(entry["id"], None)
        self._total -= 1
        self._outside -= entry["outside"]
        left = self._conns.get(entry["key"], 1) - 1
        if left > 0:
            self._conns[entry["key"]] = left
        else:
            self._conns.pop(entry["key"], None)

    def _never_finishes(self, key: str) -> bool:
        times = self._unfinished.get(key, ())
        return len(times) == UNFINISHED and time.monotonic() - times[0] <= UNFINISHED_S

    def _gives_way(self, pool: list[dict[str, Any]]) -> dict[str, Any]:
        """First the oldest one that got its answer and is only held open for a next request: its app just connects again.
        Then the oldest connection of an address that keeps opening connections without ever sending a whole request.
        That bans nobody: it counts only while the server is full, so the owner's key still works from there.
        Then the oldest connection of the address with the most unread requests, so a few flooding addresses push out each
        other and not a visitor with one. Without such a crowd it is the oldest of all: a home where many phones share
        an address must not lose to a flood from many addresses with one connection each."""
        answered = [e for e in pool if e.get("whole")]
        if answered:
            return min(answered, key=lambda e: e["since"])
        waiting = Counter(e["key"] for e in pool)
        known = {key for key in waiting if self._never_finishes(key)}
        if known:
            return min((e for e in pool if e["key"] in known), key=lambda e: e["since"])
        most = max(waiting.values())
        if most >= CROWD:
            pool = [e for e in pool if waiting[e["key"]] == most]
        return min(pool, key=lambda e: e["since"])

    def process_request(self, request: Any, client_address: Any) -> None:
        address = client_address[0]
        key, outside = Guard.key_for(address), address not in LOOPBACK
        cap = MAX_CONNECTIONS_SHARED if not outside or address in self.trusted_proxies else MAX_CONNECTIONS
        with self._conn_lock:
            own_full = self._conns.get(key, 0) >= cap
            if own_full or self._total >= MAX_CONNECTIONS_TOTAL or (outside and self._outside >= MAX_CONNECTIONS_OUTSIDE):
                pool = [e for e in self._waiting.values() if (e["key"] == key if own_full else e["outside"])]
                if not pool:
                    self.shutdown_request(request)
                    return
                victim = self._gives_way(pool)
                self._release_locked(victim)
                with contextlib.suppress(OSError, ValueError):
                    victim["request"].shutdown(socket.SHUT_RDWR)
            entry = {"id": next(self._ids), "key": key, "outside": outside, "since": time.monotonic(),
                     "request": request, "released": False, "whole": False}
            self._waiting[entry["id"]] = entry
            self._conns[key] = self._conns.get(key, 0) + 1
            self._total += 1
            self._outside += outside
        try:
            threading.Thread(target=self._serve_one, args=(request, client_address, entry), daemon=True).start()
        except BaseException:  # no thread was started, so nothing else gives the place back
            with self._conn_lock:
                self._release_locked(entry)
            raise

    def _serve_one(self, request: Any, client_address: Any, entry: dict[str, Any]) -> None:
        self._local.entry = entry
        try:
            self.process_request_thread(request, client_address)
        finally:
            with self._conn_lock:
                self._release_locked(entry)

    def gave_way(self) -> bool:
        entry = getattr(self._local, "entry", None)
        return entry is not None and entry["released"]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A visitor who hangs up is normal, and a flood of them must not fill the console. Anything else is one
        line with the kind of error, never a traceback."""
        exc = sys.exc_info()[1]
        if not isinstance(exc, OSError):
            print(f"request from {client_address[0]} failed: {type(exc).__name__}", file=sys.stderr, flush=True)

    def mark_waiting(self, waiting: bool) -> None:
        """The handler says whether its connection still waits for a request, or has read one whole."""
        entry = getattr(self._local, "entry", None)
        if entry is None:
            return
        with self._conn_lock:
            if not waiting:
                entry["whole"] = True
                self._waiting.pop(entry["id"], None)
            elif not entry["released"]:
                entry["since"] = time.monotonic()
                self._waiting[entry["id"]] = entry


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
                admin_key: str | None = None, trusted_proxies=(),
                entry_passphrase: str | None = None) -> ThreadingHTTPServer:
    """Local by default. Another address needs TLS (cert, key) or accept_plain_http=True.

    admin_key enables creating users over HTTP (POST /users with X-Admin-Key). None means it is off.
    A set admin key must be at least MIN_ADMIN_KEY_CHARS characters, or the server refuses to start.
    """
    trusted = parse_trusted_proxies(trusted_proxies)  # checked before anything is bound
    if entry_passphrase is not None:
        entry_gate.check_strength(entry_passphrase)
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
    server.trusted_proxies = trusted  # type: ignore[attr-defined]
    server.guard = Guard(on_event=service.security_event,  # type: ignore[attr-defined]
                         store=getattr(service, "ban_store", None))
    server.entry_passphrase = entry_passphrase  # type: ignore[attr-defined]
    server.entry_limiter = entry_gate.EntryLimiter()  # type: ignore[attr-defined]
    return server
