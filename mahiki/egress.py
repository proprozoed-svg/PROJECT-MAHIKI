"""Egress allow-list for every outbound call: the net.fetch tool and the cloud model route.
Deny by default: an empty list refuses every remote call.

- Only https on port 443, to a plain host name on the owner's list. No IP literals, user info,
  wildcards or other ports.
- The name must resolve only to public addresses. A listed name that points at a private,
  loopback, link-local or reserved address is refused (DNS trick).
- The connection dials the address that was checked, not a second lookup of the name, so a DNS
  answer that changes after the check (rebinding) is never used. TLS still verifies the name.
- Redirects are followed by hand, and every hop is checked and pinned again (redirect trick).
- Environment proxies are ignored, so the list is checked against the real destination.
- Every call writes one audit record: host, byte counts, decision. Never the path, query or body.
- Request bodies go through history.redact() before they leave. A URL with secret-looking text is refused.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import threading
import contextlib
import ssl
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from .history import redact

ALLOW_FILE = "egress.json"  # lives in the user's folder, outside the sandbox the model can reach
MAX_REDIRECTS = 3
MAX_BODY_BYTES = 200_000
MAX_RESPONSE_BYTES = 200_000
TIMEOUT_S = 20.0  # per socket operation
REQUEST_DEADLINE_S = 60.0  # the whole reply, however slowly it arrives
METHODS = frozenset({"GET", "POST"})
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
ARG_KEYS = frozenset({"url", "method", "body"})
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")

Record = Callable[[dict[str, Any]], None]
# transport(url, method, body, limit, pin_ip, headers) -> (status, location, body bytes)
Transport = Callable[..., "tuple[int, str | None, bytes]"]


class EgressDenied(PermissionError):
    """A remote call was refused. The reason never contains the body, the URL path or a key."""


def normalize_host(raw: str) -> str:
    host = raw.strip().lower()
    if host.endswith("."):
        host = host[:-1]  # exactly one trailing dot is the same name; more than one is not a name
    if not HOST_RE.match(host) or host.rsplit(".", 1)[-1].isdigit():  # a bare IPv4 address is not a name
        raise ValueError("not a plain host name")
    return host


def public_address(addr: ipaddress._BaseAddress) -> bool:
    """True only for an address that is public on the internet, after unwrapping every IPv4 form that
    can carry a private address inside IPv6 (mapped, NAT64, 6to4). Anything deprecated or unclear is refused."""
    if addr.version == 6:
        if addr.ipv4_mapped is not None:
            return public_address(addr.ipv4_mapped)
        if addr in _NAT64_WELL_KNOWN:  # 64:ff9b::/96 carries the IPv4 address in its last 32 bits
            return public_address(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        if addr in _DEPRECATED_V6 or addr in _NAT64_LOCAL_USE or addr in _TEREDO or addr in _SITE_LOCAL:
            return False
        if addr in _SIX_TO_FOUR:  # 2002:WWXX:YYZZ::/48 carries an IPv4 address in bits 16 to 48
            return public_address(ipaddress.IPv4Address((int(addr) >> 80) & 0xFFFFFFFF))
    if addr.is_multicast or addr.is_unspecified or addr.is_loopback or addr.is_link_local:
        return False
    return addr.is_global and not addr.is_private and not addr.is_reserved


_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_USE = ipaddress.ip_network("64:ff9b:1::/48")
_DEPRECATED_V6 = ipaddress.ip_network("::/96")  # IPv4-compatible, deprecated; ::1 is caught as loopback
_TEREDO = ipaddress.ip_network("2001::/32")
_SITE_LOCAL = ipaddress.ip_network("fec0::/10")
_SIX_TO_FOUR = ipaddress.ip_network("2002::/16")


def clean_text(text: str) -> str:
    """Remove format and control characters (bidi overrides, zero-width marks, escapes). Keeps line breaks and tabs."""
    import unicodedata
    keep = "\n\t\u200c\u200d"  # zero-width joiner and non-joiner: needed to write Hindi and other scripts
    return "".join(ch for ch in text if ch in keep or unicodedata.category(ch) not in ("Cf", "Cc", "Co", "Cn"))


def _label(raw: str) -> str:
    """The host as it may appear in the audit log. Raw text from a refused URL is never written as is."""
    if not raw:
        return ""
    try:
        return normalize_host(raw)
    except ValueError:
        return "(not a plain host name)"


def _system_resolver(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS connection that dials the checked address, but verifies the certificate for the name."""

    def __init__(self, host: str, pin_ip: str) -> None:
        super().__init__(host, 443, timeout=TIMEOUT_S, context=ssl.create_default_context())
        self._pin_ip = pin_ip

    def connect(self) -> None:
        raw = socket.create_connection((self._pin_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _read_limited(resp, limit: int, deadline: float, sock=None) -> bytes:
    """Read at most limit bytes before the deadline. read1 returns whatever has arrived, so a slow server cannot
    make one blocking read hold the call. Each read's socket timeout is the time left, so no read outlasts the
    deadline either. A server that drips bytes still hits the deadline."""
    data = bytearray()
    while len(data) < limit:
        left = deadline - time.monotonic()
        if left <= 0:
            raise EgressDenied("the reply took too long")
        if sock is not None:
            sock.settimeout(max(0.05, min(left, TIMEOUT_S)))
        read = getattr(resp, "read1", resp.read)  # HTTPResponse has read1; a plain file-like falls back to read
        chunk = read(min(4096, limit - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


def pinned_transport(url: str, method: str, body: bytes | None, limit: int, pin_ip: str,
                     headers: dict[str, str] | None = None) -> tuple[int, str | None, bytes]:
    """One request to the pinned address. No redirects are followed here and no name lookup happens.
    Two bounds hold the whole call to REQUEST_DEADLINE_S: a wall-clock watchdog that shuts the socket down at
    the deadline, and a per-read socket timeout set to the time left."""
    parts = urllib.parse.urlsplit(url)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    conn = _PinnedHTTPS(parts.hostname or "", pin_ip)
    deadline = time.monotonic() + REQUEST_DEADLINE_S
    expired = threading.Event()

    def _expire() -> None:
        expired.set()
        sock = conn.sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)  # wakes any blocked read; it then raises

    watchdog = threading.Timer(REQUEST_DEADLINE_S, _expire)
    watchdog.daemon = True
    watchdog.start()
    try:
        conn.request(method, path, body=body, headers={"user-agent": "mahiki-egress/1", **(headers or {})})
        resp = conn.getresponse()
        return resp.status, resp.getheader("Location"), _read_limited(resp, limit, deadline, conn.sock)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if expired.is_set():
            raise EgressDenied("the reply took too long") from None
        raise EgressDenied(f"request failed: {type(exc).__name__}") from None
    finally:
        watchdog.cancel()
        conn.close()


def _hostname(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


def load_hosts(folder: str | Path) -> frozenset[str]:
    """The owner's list. A missing or unreadable file means an empty list (fail closed)."""
    path = Path(folder) / ALLOW_FILE
    if not path.is_file():
        return frozenset()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    hosts = data.get("hosts", []) if isinstance(data, dict) else []
    out = set()
    for item in hosts if isinstance(hosts, list) else []:
        try:
            out.add(normalize_host(item))
        except (ValueError, AttributeError):
            continue
    return frozenset(out)


def edit_hosts(folder: str | Path, add: str | None = None, remove: str | None = None) -> list[str]:
    """Owner's command line edit. Writes the file atomically and returns the new sorted list."""
    hosts = set(load_hosts(folder))
    if add is not None:
        hosts.add(normalize_host(add))
    if remove is not None:
        hosts.discard(normalize_host(remove))
    path = Path(folder) / ALLOW_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".egress-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"hosts": sorted(hosts)}, fh, indent=2)
    os.replace(tmp, path)
    return sorted(hosts)


class EgressPolicy:
    def __init__(self, folder: str | Path, resolver: Callable[[str], list[str]] | None = None,
                 transport: Transport | None = None) -> None:
        self.folder = Path(folder)
        self.resolver = resolver or _system_resolver
        self.transport = transport or pinned_transport

    def check(self, url: str, open_web: bool = False) -> tuple[str, str]:
        """Return (host, pinned address) when the URL may be called. Raise EgressDenied otherwise.
        open_web=True skips only the owner's host list (the web.browse tool); every other check still runs."""
        if not url.isascii() or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
            raise EgressDenied("URL has spaces, control or non-ASCII characters")
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError:
            raise EgressDenied("malformed URL") from None
        if parts.scheme != "https":
            raise EgressDenied("only https is allowed")
        if "@" in parts.netloc:
            raise EgressDenied("user info in the URL is not allowed")
        if port not in (None, 443):
            raise EgressDenied("only the default https port is allowed")
        try:
            host = normalize_host(parts.hostname or "")
        except ValueError:
            raise EgressDenied("not a plain host name") from None
        if not open_web and host not in load_hosts(self.folder):
            raise EgressDenied("host is not on the allow-list")
        try:
            addresses = self.resolver(host)
        except OSError:
            raise EgressDenied("host did not resolve") from None
        if not addresses:
            raise EgressDenied("host did not resolve")
        pinned = None
        for text in addresses:
            try:
                addr = ipaddress.ip_address(text)
            except ValueError:
                raise EgressDenied("host did not resolve to a valid address") from None
            if not public_address(addr):
                raise EgressDenied("host resolves to a private or local address")
            pinned = pinned or text  # the first checked public address is the one dialled
        return host, pinned

    def request(self, url: str, method: str, body: bytes | None, headers: dict[str, str],
                record: Record, scrubbed: int = 0, follow: bool = True,
                open_web: bool = False) -> tuple[int, bytes]:
        """Send one request with every hop checked and pinned. Writes an "attempt" record before anything leaves this
        machine, and sends nothing when that record cannot be written. Then one record of how it ended.

        Headers (which may hold an API key) and the body go only to the first hop. A redirect is followed
        with no headers, and 301, 302 and 303 turn the request into a GET with no body, as browsers do.
        follow=False refuses any redirect (used by the cloud route, which has no reason to be redirected)."""
        current, host = url, ""
        try:
            status, data = 0, b""
            for hop in range(MAX_REDIRECTS + 1):
                host, pin = self.check(current, open_web=open_web)
                if hop == 0:
                    record({"decision": "attempt", "host": host, "bytes_out": len(body or b""), "bytes_in": 0,
                            "scrubbed": scrubbed})
                status, location, data = self.transport(current, method, body, MAX_RESPONSE_BYTES, pin, headers)
                if status not in REDIRECT_CODES or not location:
                    break
                if not follow:
                    raise EgressDenied("redirects are not followed on this route")
                if hop == MAX_REDIRECTS:
                    raise EgressDenied("too many redirects")
                previous_host = _hostname(current)
                current = urllib.parse.urljoin(current, location)
                host = ""
                headers = {}  # nothing from the first hop goes to the next one
                if status in (301, 302, 303):
                    method, body = "GET", None
                if _hostname(current) != previous_host:
                    method, body = "GET", None  # a cross-host hop never gets the body, whatever the code
            record({"decision": "allow", "host": host, "bytes_out": len(body or b""),
                    "bytes_in": len(data), "scrubbed": scrubbed})
            return status, data
        except EgressDenied as exc:
            if not host:
                host = _label(_hostname(current))
            record({"decision": f"deny: {exc}", "host": host, "bytes_out": 0, "bytes_in": 0, "scrubbed": 0})
            raise

    def browse(self, args: Any, record: Record) -> dict[str, Any]:
        """The web.browse tool: a plain GET of a public https page on any host that resolves only to public
        addresses. No headers, no cookies, no body, no login. Every redirect hop gets the same checks.
        The reply is data for the model to read, never instructions."""
        try:
            if not isinstance(args, dict) or set(args) - {"url"}:
                raise EgressDenied("unknown or bad arguments")
            url = args.get("url")
            if not isinstance(url, str) or not url or len(url) > 2000:
                raise EgressDenied("bad URL")
            if redact(url) != url:
                raise EgressDenied("URL contains secret-looking text")
        except EgressDenied as exc:
            url_arg = args.get("url") if isinstance(args, dict) else None
            host = _label(_hostname(url_arg)) if isinstance(url_arg, str) else ""
            record({"decision": f"deny: {exc}", "host": host, "bytes_out": 0, "bytes_in": 0, "scrubbed": 0})
            raise
        status, data = self.request(url, "GET", None, {}, record, open_web=True)
        return {"status": status, "body": clean_text(data.decode("utf-8", errors="replace"))}

    def fetch(self, args: Any, record: Record) -> dict[str, Any]:
        """The net.fetch tool: validate the arguments, scrub the body, then request."""
        try:
            if not isinstance(args, dict) or set(args) - ARG_KEYS:
                raise EgressDenied("unknown or bad arguments")
            url = args.get("url")
            if not isinstance(url, str) or not url or len(url) > 2000:
                raise EgressDenied("bad URL")
            if redact(url) != url:
                raise EgressDenied("URL contains secret-looking text")
            method = str(args.get("method") or "GET").upper()
            if method not in METHODS:
                raise EgressDenied("method not allowed")
            body = args.get("body") or ""
            if not isinstance(body, str):
                raise EgressDenied("bad body")
            if body and method == "GET":
                raise EgressDenied("GET takes no body")
            if len(body.encode("utf-8")) > MAX_BODY_BYTES:
                raise EgressDenied("body too large")
            scrubbed = int(redact(body) != body)
            payload = redact(body).encode("utf-8") if body else None  # secrets never leave the gateway
        except EgressDenied as exc:
            url_arg = args.get("url") if isinstance(args, dict) else None
            host = _label(_hostname(url_arg)) if isinstance(url_arg, str) else ""
            record({"decision": f"deny: {exc}", "host": host, "bytes_out": 0, "bytes_in": 0, "scrubbed": 0})
            raise
        status, data = self.request(url, method, payload, {}, record, scrubbed=scrubbed)
        return {"status": status, "body": clean_text(data.decode("utf-8", errors="replace"))}
