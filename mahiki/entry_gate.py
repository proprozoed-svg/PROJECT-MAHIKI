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


WEAK_WORDS = ("password", "passw0rd", "qwerty", "letmein", "welcome", "admin", "login", "secret",
              "iloveyou", "mahiki", "family")  # a short general list, matched anywhere, any case
KEYBOARD_ROWS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm")
STEP_RUN = 4  # four characters in a row that step up or down by one, such as abcd or 4321


def check_strength(value: str) -> None:
    """General rules, not a list of values. Refuses with the rule's name only, never the value."""
    if not value.isascii() or not value.isprintable():
        raise WeakPassphrase(f"{ENV_NAME} must be plain printable ASCII")
    if len(value) < MIN_CHARS:
        raise WeakPassphrase(f"{ENV_NAME} must be at least {MIN_CHARS} characters")
    kinds = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^a-zA-Z0-9]"))
    if kinds < 3:
        raise WeakPassphrase(f"{ENV_NAME} must mix at least three of: lower case, upper case, digits, symbols")
    if len(set(value)) < 10:
        raise WeakPassphrase(f"{ENV_NAME} must use at least 10 different characters")
    if re.search(r"(.)\1{7}", value):
        raise WeakPassphrase(f"{ENV_NAME} must not repeat one character 8 times in a row")
    low = value.lower()
    if any(word in low for word in WEAK_WORDS):
        raise WeakPassphrase(f"{ENV_NAME} must not contain a common word")
    for row in KEYBOARD_ROWS:
        for text in (row, row[::-1]):
            if any(text[i:i + 5] in low for i in range(len(text) - 4)):
                raise WeakPassphrase(f"{ENV_NAME} must not contain a keyboard row")
    for i in range(len(low) - STEP_RUN + 1):
        window = [ord(c) for c in low[i:i + STEP_RUN]]
        steps = [b - a for a, b in zip(window, window[1:])]
        if all(st == 1 for st in steps) or all(st == -1 for st in steps):
            raise WeakPassphrase(f"{ENV_NAME} must not contain 4 characters in a step sequence")
    half = len(low) // 2
    for k in range(4, half + 1):  # any 4+ character piece that appears twice is a repeated block
        seen = set()
        for i in range(len(low) - k + 1):
            piece = low[i:i + k]
            if piece in seen:
                raise WeakPassphrase(f"{ENV_NAME} must not repeat a block of characters")
            seen.add(piece)


def _key(address: str) -> str:
    from .defence import Guard  # the same /64 rule as the request guard
    return Guard.key_for(address)


class EntryLimiter:
    """Wrong passphrases. Per address: 20 in 10 minutes locks that address out of GUESSES for 15 minutes.
    A correct passphrase, the admin key and valid sessions are never refused, so the owner is never locked out.
    Globally: more than 200 wrong ones in 10 minutes raises one spike event (journaled and alerted)."""

    WINDOW_S = 600.0
    PER_ADDRESS = 20
    LOCK_S = 900.0
    GLOBAL = 200

    def __init__(self, clock=None) -> None:
        import threading
        import time as _time
        self.clock = clock or _time.monotonic
        self._lock = threading.Lock()
        self._per: dict[str, list[float]] = {}  # address -> recent failure times
        self._locked_until: dict[str, float] = {}
        self._global: list[float] = []
        self._spike_until = 0.0
        self._swept_at = float("-inf")

    def locked(self, address: str) -> bool:
        key = _key(address)
        with self._lock:
            return self._locked_until.get(key, 0.0) > self.clock()

    def failed(self, address: str) -> list[tuple[str, dict]]:
        """Record one wrong passphrase. Returns the events to journal and alert (possibly none)."""
        events: list[tuple[str, dict]] = []
        key = _key(address)
        with self._lock:
            now = self.clock()
            cutoff = now - self.WINDOW_S
            if len(self._per) >= 10_000 and now - self._swept_at >= self.WINDOW_S:
                self._swept_at = now  # at most one sweep per window: old addresses are forgotten
                self._per = {a: t for a, t in self._per.items() if t and t[-1] >= cutoff}
                self._locked_until = {a: u for a, u in self._locked_until.items() if u > now}
            recent = [t for t in self._per.get(key, []) if t >= cutoff]
            recent.append(now)
            if len(self._per) < 10_000 or key in self._per:
                self._per[key] = recent
            if len(recent) >= self.PER_ADDRESS and self._locked_until.get(key, 0.0) <= now:
                self._locked_until[key] = now + self.LOCK_S
                self._per[key] = []
                events.append(("entry_locked", {"address": key, "reason": "too many wrong passphrases"}))
            self._global = [t for t in self._global if t >= cutoff]
            self._global.append(now)
            if len(self._global) > self.GLOBAL and now >= self._spike_until:
                self._spike_until = now + self.WINDOW_S
                events.append(("entry_spike", {"address": "*", "reason": "wrong passphrases from many addresses"}))
        return events


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def matches(given: str | None, expected: str) -> bool:
    """Constant-time comparison. Hashing first means the length of the secret is not leaked either."""
    return hmac.compare_digest(_digest(given or ""), _digest(expected))
