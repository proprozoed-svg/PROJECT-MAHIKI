"""Checks a server or Ollama address before the app uses it.

Parses the address properly, so a name like localhost.evil.example is not treated as localhost.
Plain http is allowed only to this computer. Any other host must use https, so a key never travels
in the clear. A remote https host gets a warning, because the key will go to that host.
"""
from __future__ import annotations

import urllib.parse
from dataclasses import dataclass

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class UrlCheck:
    ok: bool
    message: str  # the reason it failed, or a warning when ok
    host: str = ""
    loopback: bool = False


def check_url(raw: str) -> UrlCheck:
    text = (raw or "").strip()
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port  # raises ValueError for a bad or out-of-range port
    except ValueError:
        return UrlCheck(False, "That address is not valid. Example: http://localhost:8765")
    if parts.scheme not in ("http", "https"):
        return UrlCheck(False, "The address must start with http:// or https://.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return UrlCheck(False, "Addresses with a user name or password are not allowed.")
    host = (parts.hostname or "").lower()
    if not host:
        return UrlCheck(False, "The address needs a host name, for example localhost.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return UrlCheck(False, "Use only the host and port, for example http://localhost:8765.")
    loopback = host in LOOPBACK
    if not loopback and parts.scheme != "https":
        return UrlCheck(False, f"{host} is not this computer. Use https:// for a server somewhere else, "
                               "so your key is not sent in the clear.", host, False)
    if not loopback:
        return UrlCheck(True, f"Warning: your key will be sent to {host}, which is not this computer. "
                              "Only continue if you trust that server.", host, False)
    return UrlCheck(True, "", host, True)
