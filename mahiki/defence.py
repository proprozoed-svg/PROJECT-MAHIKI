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

import ipaddress
import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

RATE_LIMIT = 600  # requests per address per RATE_WINDOW_S
RATE_WINDOW_S = 60.0
PROBE_LIMIT = 40  # refused requests per address per PROBE_WINDOW_S
PROBE_WINDOW_S = 300.0
BAN_STEPS_S = (15 * 60, 60 * 60, 6 * 60 * 60, 24 * 60 * 60)
STRIKE_RESET_S = 24 * 60 * 60
PROBE_STATUSES = frozenset({400, 401, 403, 404, 405, 408, 429, 501})  # 429 counts too: lock answers must not be free guesses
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
                 exempt: frozenset[str] = LOOPBACK, store: str | Path | None = None) -> None:
        self.clock = clock
        self.on_event = on_event
        self.exempt = exempt  # addresses never banned or rate limited (the server's own machine, by default)
        self._lock = threading.Lock()
        self._recs: dict[str, _Record] = {}
        self.store = Path(store) if store else None  # bans survive a restart when a store is given
        self._load()

    @staticmethod
    def key_for(address: str) -> str:
        """IPv6 is counted per /64: one home network is one key, not 2^64 addresses."""
        try:
            addr = ipaddress.ip_address(address)
        except ValueError:
            return address
        mapped = getattr(addr, "ipv4_mapped", None)
        if mapped is not None:  # ::ffff:203.0.113.7 is that IPv4 address, not one shared /64
            return str(mapped)
        if addr == ipaddress.IPv6Address("::1"):
            return "::1"
        if addr.version == 6:
            return str(ipaddress.ip_network(f"{addr}/64", strict=False))
        return address

    # --- queries ---------------------------------------------------------

    def banned_for(self, address: str) -> float:
        """Seconds left on the ban for this address, 0.0 when it is not banned."""
        address = self.key_for(address)
        with self._lock:
            rec = self._recs.get(address)
            if rec is None:
                return 0.0
            return max(0.0, rec.banned_until - self.clock())

    def admit(self, address: str) -> str | None:
        """Call once per request before anything else. Returns None to serve it, or a refusal reason."""
        key = self.key_for(address)
        if key in self.exempt:
            return None
        event = None
        with self._lock:
            now = self.clock()
            rec = self._record(key, now)
            if rec.banned_until > now:
                return "temporarily blocked"
            _trim(rec.requests, now - RATE_WINDOW_S)
            rec.requests.append(now)
            if len(rec.requests) <= RATE_LIMIT:
                return None
            event = self._ban(key, rec, now, "rate limit")
        self._emit(event)
        return "too many requests from this address; slow down"

    def refused(self, address: str, status: int) -> None:
        """Call after an answer. Counts refused requests; too many is an intrusion and bans the address."""
        key = self.key_for(address)
        if key in self.exempt or status not in PROBE_STATUSES:
            return
        event = None
        with self._lock:
            now = self.clock()
            rec = self._record(key, now)
            if rec.banned_until > now:
                return  # refusals during a ban do not extend it; the ban runs its course
            _trim(rec.probes, now - PROBE_WINDOW_S)
            rec.probes.append(now)
            if len(rec.probes) > PROBE_LIMIT:
                event = self._ban(key, rec, now, "too many refused requests")
        self._emit(event)

    def unban(self, address: str) -> bool:
        """Lift a ban now. The strike count is kept, so the next offence is still escalated."""
        key = self.key_for(address)
        with self._lock:
            rec = self._recs.get(key)
            if rec is None or rec.banned_until <= self.clock():
                return False
            rec.banned_until = 0.0
            rec.probes.clear()
            rec.requests.clear()
            self._save()
        self._emit(("unbanned", {"address": key, "by": "owner"}))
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
                self._make_room(now)
            rec = self._recs.setdefault(address, _Record())
        return rec

    def _make_room(self, now: float) -> None:
        """Constant work per new address: look at the oldest 64 records only. Prefer a quiet record with no
        strikes; else any quiet one; a record with an active ban is kept if at all possible."""
        victim = None
        for count, (address, rec) in enumerate(self._recs.items()):
            if rec.banned_until <= now and rec.strikes == 0:
                victim = address
                break
            if victim is None and rec.banned_until <= now:
                victim = address
            if count >= 63 and victim is not None:
                break
        if victim is None:
            # The oldest 64 are all banned: look further for any record that is not banned. A live ban is
            # never evicted; if every record is banned, the table grows instead (bounded by 2 x MAX_TRACKED).
            for address, rec in self._recs.items():
                if rec.banned_until <= now:
                    victim = address
                    break
        if victim is None:
            if len(self._recs) < 2 * MAX_TRACKED:
                return
            victim = next(iter(self._recs))
        del self._recs[victim]

    def _load(self) -> None:
        if self.store is None or not self.store.is_file():
            return
        try:
            data = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        wall = time.time()
        now = self.clock()
        for item in data if isinstance(data, list) else []:
            try:
                rec = _Record()
                left = max(0.0, float(item["until_wall"]) - wall)
                rec.banned_until = now + left
                rec.strikes = int(item["strikes"])
                rec.last_strike = now - max(0.0, wall - float(item["strike_wall"]))
                self._recs[str(item["address"])[:64]] = rec
            except (KeyError, TypeError, ValueError):
                continue

    def _save(self) -> None:
        if self.store is None:
            return
        wall = time.time()
        now = self.clock()
        out = [{"address": a, "strikes": r.strikes, "until_wall": wall + (r.banned_until - now),
                "strike_wall": wall - (now - r.last_strike)}
               for a, r in self._recs.items() if r.strikes]
        tmp = self.store.with_suffix(".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(out[:MAX_TRACKED], fh)
            os.replace(tmp, self.store)
        except OSError:
            pass  # persistence is best effort; the ban is still active in memory

    def _ban(self, address: str, rec: _Record, now: float, reason: str) -> tuple[str, dict[str, Any]]:
        if rec.last_strike and now - rec.last_strike > STRIKE_RESET_S:
            rec.strikes = 0
        step = min(rec.strikes, len(BAN_STEPS_S) - 1)
        rec.strikes += 1
        rec.last_strike = now
        rec.banned_until = now + BAN_STEPS_S[step]
        rec.probes.clear()
        rec.requests.clear()
        self._save()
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
