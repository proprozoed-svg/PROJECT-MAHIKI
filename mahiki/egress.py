"""Egress allow-list for network tools. Deny by default: an empty list refuses every remote call.

- Only https on port 443, to a plain host name on the owner's list. No IP literals, user info,
  wildcards or other ports.
- The name must resolve only to public addresses. A listed name that points at a private,
  loopback, link-local or reserved address is refused (DNS trick).
- Redirects are followed by hand, and every hop goes through the same check (redirect trick).
- Environment proxies are ignored, so the list is checked against the real destination.
- Every call writes one audit record: host, byte counts, decision. Never the path, query or body.
- A request body goes through history.redact() before it leaves. A URL with secret-looking text is refused.

Known gap: the name is resolved before the connection, not pinned to it, so a DNS rebinding
change between the check and the connect is not closed (see README, NOT_BUILT).
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .history import redact

ALLOW_FILE = "egress.json"  # lives in the user's folder, outside the sandbox the model can reach
MAX_REDIRECTS = 3
MAX_BODY_BYTES = 200_000
MAX_RESPONSE_BYTES = 200_000
METHODS = frozenset({"GET", "POST"})
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
ARG_KEYS = frozenset({"url", "method", "body"})
HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")

Record = Callable[[dict[str, Any]], None]


class EgressDenied(PermissionError):
    """A remote call was refused. The reason never contains the body or the URL path."""


def normalize_host(raw: str) -> str:
    host = raw.strip().lower().rstrip(".")
    if not HOST_RE.match(host) or host.rsplit(".", 1)[-1].isdigit():  # a bare IPv4 address is not a name
        raise ValueError("not a plain host name")
    return host


def _system_resolver(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})


class _NoAutoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # redirects come back to EgressPolicy.fetch, which checks each hop


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoAutoRedirect)


def urllib_transport(url: str, method: str, body: bytes | None, limit: int, timeout: float = 20.0) -> tuple[int, str | None, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers={"user-agent": "mahiki-egress/1"})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Location"), resp.read(limit)
    except urllib.error.HTTPError as exc:  # 3xx lands here because redirects are not followed
        data = b""
        try:
            data = exc.read(limit)
        except OSError:
            pass
        return exc.code, exc.headers.get("Location"), data
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise EgressDenied(f"request failed: {type(exc).__name__}") from None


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
                 transport: Callable[..., tuple[int, str | None, bytes]] | None = None) -> None:
        self.folder = Path(folder)
        self.resolver = resolver or _system_resolver
        self.transport = transport or urllib_transport

    def check(self, url: str) -> str:
        """Return the host when the URL may be called. Raise EgressDenied otherwise."""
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
        if host not in load_hosts(self.folder):
            raise EgressDenied("host is not on the allow-list")
        try:
            addresses = self.resolver(host)
        except OSError:
            raise EgressDenied("host did not resolve") from None
        if not addresses:
            raise EgressDenied("host did not resolve")
        for text in addresses:
            addr = ipaddress.ip_address(text)
            if addr.version == 6 and addr.ipv4_mapped is not None:
                addr = addr.ipv4_mapped
            if not addr.is_global:
                raise EgressDenied("host resolves to a private or local address")
        return host

    def fetch(self, args: Any, record: Record) -> dict[str, Any]:
        """Run one net.fetch call. Every outcome writes one record: host, byte counts, decision."""
        current_host = ""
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
            scrubbed = redact(body) != body
            body = redact(body)  # secrets in the body never leave the gateway

            current = url
            status, data = 0, b""
            for hop in range(MAX_REDIRECTS + 1):
                current_host = self.check(current)
                status, location, data = self.transport(
                    current, method, body.encode("utf-8") if body else None, MAX_RESPONSE_BYTES)
                if status not in REDIRECT_CODES or not location:
                    break
                if hop == MAX_REDIRECTS:
                    raise EgressDenied("too many redirects")
                current = urllib.parse.urljoin(current, location)
                current_host = ""
                if status == 303:
                    method, body = "GET", ""
            record({"decision": "allow", "host": current_host, "bytes_out": len(body.encode("utf-8")),
                    "bytes_in": len(data), "scrubbed": int(scrubbed)})
            return {"status": status, "body": data.decode("utf-8", errors="replace")}
        except EgressDenied as exc:
            if not current_host and isinstance(args, dict) and isinstance(args.get("url"), str):
                current_host = urllib.parse.urlsplit(args["url"]).hostname or ""
            record({"decision": f"deny: {exc}", "host": current_host, "bytes_out": 0, "bytes_in": 0, "scrubbed": 0})
            raise
