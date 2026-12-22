"""One entry passphrase for the whole server, read from the environment at start. Never stored.

- Set MAHIKI_ENTRY_PASSPHRASE in the server's environment (a deploy secret, never the repo).
- Every request except health and the index must send it in the X-Entry-Passphrase header.
- Strength is enforced at startup: at least 16 characters, at least three kinds of character
  (lower, upper, digit, other), and no single character repeated 8 times in a row.
- The value is never written to a log, journal, audit line, error message or response. Errors name
  the rule, never the value.
- Unset means the gate is off. The server says so once at start on a non-loopback address.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re

ENV_NAME = "MAHIKI_ENTRY_PASSPHRASE"
MIN_CHARS = 16
HEADER = "X-Entry-Passphrase"
OPEN_PATHS = frozenset({"/", "/api/v1/health"})  # nothing secret in these two


class WeakPassphrase(ValueError):
    """The configured passphrase does not meet the rules. The message names the rule only."""


def load(env: dict[str, str] | None = None) -> str | None:
    """The configured passphrase, checked for strength, or None when the gate is off."""
    value = (env if env is not None else os.environ).get(ENV_NAME)
    if value is None or value == "":
        return None
    check_strength(value)
    return value


def check_strength(value: str) -> None:
    if len(value) < MIN_CHARS:
        raise WeakPassphrase(f"{ENV_NAME} must be at least {MIN_CHARS} characters")
    kinds = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^a-zA-Z0-9]"))
    if kinds < 3:
        raise WeakPassphrase(f"{ENV_NAME} must mix at least three of: lower case, upper case, digits, symbols")
    if re.search(r"(.)\1{7}", value):
        raise WeakPassphrase(f"{ENV_NAME} must not repeat one character 8 times in a row")


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def matches(given: str | None, expected: str) -> bool:
    """Constant-time comparison. Hashing first means the length of the secret is not leaked either."""
    return hmac.compare_digest(_digest(given or ""), _digest(expected))
