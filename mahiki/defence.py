"""Intrusion defence for the HTTP API: detect, block, log, alert. Defence only.

It never reaches out to, probes or acts on a visitor's device or network. Its whole job is to
make guessing and scanning slow, to refuse the source for a while, and to tell the owner at once.

- Rate limit: more than RATE_LIMIT requests from one address inside RATE_WINDOW_S is refused (429).
- Probes: refused requests (401, 403, 404, 405) from one address are counted. More than PROBE_LIMIT
  inside PROBE_WINDOW_S counts as an intrusion.
- Ban: an intrusion bans that address for BAN_STEPS_S, escalating on repeat offences (15 min, 1 h,
  6 h, then 24 h). A banned address gets 429 on every route. The owner's correct admin key always
  gets through, so a ban can never lock the owner out of the kill switch.
- Strikes reset after STRIKE_RESET_S without an offence.
- Loopback addresses are never banned or rate limited. They are logged. Behind a reverse proxy every
  visitor looks like loopback, so this guard does nothing useful there; see docs/API.md.
- Every ban, unban and rate-limit trip is passed to on_event, which the Service journals (auth.jsonl)
  and forwards to the owner's alert hook. An error in on_event never changes the answer to a request.
- Memory is bounded: at most MAX_TRACKED addresses. A full table forgets the oldest quiet address first.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

RATE_LIMIT = 600  # requests per address per RATE_WINDOW_S
RATE_WINDOW_S = 60.0
PROBE_LIMIT = 40  # refused requests per address per PROBE_WINDOW_S
PROBE_WINDOW_S = 300.0
BAN_STEPS_S = (15 * 60, 60 * 60, 6 * 60 * 60, 24 * 60 * 60)
STRIKE_RESET_S = 24 * 60 * 60
PROBE_STATUSES = frozenset({401, 403, 404, 405})
MAX_TRACKED = 10_000
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})

EventHook = Callable[[str, dict[str, Any]], None]


class _Record:
    __slots__ = ("requests", "probes", "strikes", "last_strike", "banned_until")

    def __init__(self) -> None:
        self.requests: deque[float] = deque()
        self.probes: deque[float] = deque()
        self.strikes = 0
        self.last_strike = 0.0
        self.banned_until = 0.0


class Guard:
    """Per-address rate limits, probe counts and escalating bans. Thread safe; all state in memory."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, on_event: EventHook | None = None,
                 exempt: frozenset[str] = LOOPBACK) -> None:
        self.clock = clock
        self.on_event = on_event
        self.exempt = exempt  # addresses never banned or rate limited (the server's own machine, by default)
        self._lock = threading.Lock()
        self._recs: dict[str, _Record] = {}

    # --- queries ---------------------------------------------------------

    def banned_for(self, address: str) -> float:
        """Seconds left on the ban for this address, 0.0 when it is not banned."""
        with self._lock:
            rec = self._recs.get(address)
            if rec is None:
                return 0.0
            return max(0.0, rec.banned_until - self.clock())

    def admit(self, address: str) -> str | None:
        """Call once per request before anything else. Returns None to serve it, or a refusal reason."""
        if address in self.exempt:
            return None
        event = None
        with self._lock:
            now = self.clock()
            rec = self._record(address, now)
            if rec.banned_until > now:
                return "temporarily blocked"
            _trim(rec.requests, now - RATE_WINDOW_S)
            rec.requests.append(now)
            if len(rec.requests) <= RATE_LIMIT:
                return None
            event = self._ban(address, rec, now, "rate limit")
        self._emit(event)
        return "too many requests from this address; slow down"

    def refused(self, address: str, status: int) -> None:
        """Call after an answer. Counts refused requests; too many is an intrusion and bans the address."""
        if address in self.exempt or status not in PROBE_STATUSES:
            return
        event = None
        with self._lock:
            now = self.clock()
            rec = self._record(address, now)
            _trim(rec.probes, now - PROBE_WINDOW_S)
            rec.probes.append(now)
            if len(rec.probes) > PROBE_LIMIT:
                event = self._ban(address, rec, now, "too many refused requests")
        self._emit(event)

    def unban(self, address: str) -> bool:
        """Lift a ban now. The strike count is kept, so the next offence is still escalated."""
        with self._lock:
            rec = self._recs.get(address)
            if rec is None or rec.banned_until <= self.clock():
                return False
            rec.banned_until = 0.0
            rec.probes.clear()
            rec.requests.clear()
        self._emit(("unbanned", {"address": address, "by": "owner"}))
        return True

    def bans(self) -> list[dict[str, Any]]:
        """Addresses banned right now, for the owner's admin view. Addresses only, never request content."""
        with self._lock:
            now = self.clock()
            return [
                {"address": a, "seconds_left": round(r.banned_until - now), "strikes": r.strikes}
                for a, r in self._recs.items() if r.banned_until > now
            ]

    # --- internals (caller holds the lock) ---------------------------------

    def _record(self, address: str, now: float) -> _Record:
        rec = self._recs.get(address)
        if rec is None:
            if len(self._recs) >= MAX_TRACKED:
                self._forget_quiet(now)
            rec = self._recs.setdefault(address, _Record())
        return rec

    def _forget_quiet(self, now: float) -> None:
        for address in [a for a, r in self._recs.items()
                        if r.banned_until <= now and not r.requests and not r.probes]:
            del self._recs[address]
            if len(self._recs) < MAX_TRACKED * 0.9:
                return
        if len(self._recs) >= MAX_TRACKED:  # all busy: drop the one with the oldest strike
            oldest = min(self._recs, key=lambda a: self._recs[a].last_strike)
            del self._recs[oldest]

    def _ban(self, address: str, rec: _Record, now: float, reason: str) -> tuple[str, dict[str, Any]]:
        if rec.last_strike and now - rec.last_strike > STRIKE_RESET_S:
            rec.strikes = 0
        step = min(rec.strikes, len(BAN_STEPS_S) - 1)
        rec.strikes += 1
        rec.last_strike = now
        rec.banned_until = now + BAN_STEPS_S[step]
        rec.probes.clear()
        rec.requests.clear()
        return "banned", {"address": address, "reason": reason, "seconds": BAN_STEPS_S[step],
                          "strikes": rec.strikes}

    def _emit(self, event: tuple[str, dict[str, Any]] | None) -> None:
        if event is None or self.on_event is None:
            return
        try:
            self.on_event(*event)
        except Exception:  # alerting must never change an answer or stop the server
            pass


def _trim(window: deque[float], cutoff: float) -> None:
    while window and window[0] < cutoff:
        window.popleft()
