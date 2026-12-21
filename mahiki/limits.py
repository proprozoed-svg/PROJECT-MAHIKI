"""Rate limits and spend caps, per user. Counters live in the user's limits.db (SQLite), so they
survive a restart and are shared by every gateway and every process that serves the user.

Every check and every count runs in one BEGIN IMMEDIATE transaction. SQLite takes the write lock for
the whole transaction, so two server processes on one data folder cannot both pass the same count.

- Per tool, per minute: DEFAULT_PER_MINUTE, or the tool's own number in PER_TOOL_PER_MINUTE.
- Tier-3 tools (irreversible): TIER3_PER_DAY in total per user per UTC day, across all tier-3 tools.
- Remote calls (tier 2, for example net.fetch): REMOTE_PER_DAY per UTC day, for the whole user.
- Cloud model tokens: TOKENS_PER_DAY per UTC day, for the whole user. Local models are not counted.

A refused call gets a plain message saying which limit it hit and when it resets. A refused call is
not counted, and it does not extend the window, so repeating it cannot push the next allowed call later
than the window allows.
"""
from __future__ import annotations

import datetime as _dt
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

DEFAULT_PER_MINUTE = 30
PER_TOOL_PER_MINUTE = {"net.fetch": 6}
TIER3_PER_DAY = 5  # total across every tier-3 tool for one user
REMOTE_PER_DAY = 50
TOKENS_PER_DAY = 200_000
DB_FILE = "limits.db"
BUSY_TIMEOUT_S = 30.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, val TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS calls (tool TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS calls_tool_ts ON calls (tool, ts);
"""
DAILY = ("day:tier3", "day:remote", "day:tokens")


class LimitExceeded(PermissionError):
    """A call was refused by a rate limit or cap. The message is safe to show to the user."""


class RateLimits:
    def __init__(self, folder: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(folder) / DB_FILE
        self.clock = clock

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction. BEGIN IMMEDIATE takes the write lock now, across processes."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for stmt in _statements():
                conn.execute(stmt)  # CREATE ... IF NOT EXISTS, inside the same transaction
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @staticmethod
    def _today(conn: sqlite3.Connection, now: float) -> str:
        """Start a new UTC day when the stored day is older. A clock that went back keeps the stored day."""
        today = _dt.datetime.fromtimestamp(now, _dt.timezone.utc).strftime("%Y-%m-%d")
        row = conn.execute("SELECT val FROM meta WHERE key = 'date'").fetchone()
        stored = row[0] if row else None
        if stored is not None and stored > today:
            return stored
        if stored != today:
            conn.executemany("DELETE FROM counters WHERE name = ?", [(name,) for name in DAILY])
            conn.execute("INSERT OR REPLACE INTO meta (key, val) VALUES ('date', ?)", (today,))
            return today
        return today

    @staticmethod
    def _get(conn: sqlite3.Connection, name: str) -> int:
        row = conn.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _add(conn: sqlite3.Connection, name: str, delta: int) -> None:
        """Add delta to a counter; it never goes below zero. A refund (negative delta) is kept as given."""
        conn.execute("INSERT INTO counters (name, value) VALUES (?, ?) "
                     "ON CONFLICT(name) DO UPDATE SET value = MAX(0, value + ?)", (name, max(0, delta), delta))

    def admit(self, tool: str, tier: int, stage: str = "all") -> None:
        """Count one attempt, or raise LimitExceeded with the reason.

        stage "request": the per-minute window is checked and the call is recorded; the daily totals are
            checked but not counted. A tier-3 request the owner then refuses uses up nothing daily.
        stage "execute": the daily totals are checked and counted. Called only when a call really runs.
        stage "all": both at once (tools that need no approval, and remote calls)."""
        if stage not in ("all", "request", "execute"):
            raise ValueError("stage must be all, request or execute")
        refusal: str | None = None
        with self._tx() as conn:
            now = self.clock()
            self._today(conn, now)
            conn.execute("DELETE FROM calls WHERE ts <= ?", (now - 60,))
            if stage in ("all", "request"):
                n, oldest = conn.execute("SELECT COUNT(*), MIN(ts) FROM calls WHERE tool = ?", (tool,)).fetchone()
                limit = PER_TOOL_PER_MINUTE.get(tool, DEFAULT_PER_MINUTE)
                if n >= limit:
                    wait = max(1, math.ceil(60 - (now - oldest)))
                    refusal = f"Rate limit: {tool} allows {limit} calls per minute. Try again in {wait}s."
            if refusal is None and tier == 3 and self._get(conn, "day:tier3") >= TIER3_PER_DAY:
                refusal = (f"Daily limit: irreversible tools allow {TIER3_PER_DAY} requests per day in total. "
                           "Resets at 00:00 UTC.")
            elif refusal is None and tier == 2 and self._get(conn, "day:remote") >= REMOTE_PER_DAY:
                refusal = f"Daily cap: {REMOTE_PER_DAY} remote calls per day reached. Resets at 00:00 UTC."
            if refusal is None and stage in ("all", "execute"):
                if tier == 3:
                    self._add(conn, "day:tier3", 1)
                if tier == 2:
                    self._add(conn, "day:remote", 1)
            if refusal is None and stage in ("all", "request"):
                conn.execute("INSERT INTO calls (tool, ts) VALUES (?, ?)", (tool, now))
        if refusal is not None:
            raise LimitExceeded(refusal)

    def spend_admit(self, estimate: int) -> tuple[str, int]:
        """Reserve the estimate for one cloud call, or refuse it when it would pass TOKENS_PER_DAY.

        The reservation is written in the same transaction as the check, so calls running at the same
        time, in one process or several, cannot all pass on the same count. Pass the returned
        reservation to spend_settle when the call ends.
        """
        refusal: str | None = None
        with self._tx() as conn:
            day = self._today(conn, self.clock())
            used = self._get(conn, "day:tokens")
            if used + estimate > TOKENS_PER_DAY:
                left = max(0, TOKENS_PER_DAY - used)
                refusal = (f"Daily token cap: {TOKENS_PER_DAY} tokens per day. This call needs about "
                           f"{estimate} and {left} are left. Resets at 00:00 UTC.")
            else:
                self._add(conn, "day:tokens", estimate)
        if refusal is not None:
            raise LimitExceeded(refusal)
        return (day, estimate)

    def spend_settle(self, reservation: tuple[str, int], actual: int) -> None:
        """Replace a reservation with the tokens the call really used (or its estimate on failure)."""
        with self._tx() as conn:
            day = self._today(conn, self.clock())
            held_date, reserved = reservation
            change = max(0, int(actual)) - (reserved if held_date == day else 0)
            self._add(conn, "day:tokens", change)

    def tokens_used_today(self) -> int:
        with self._tx() as conn:
            self._today(conn, self.clock())
            return self._get(conn, "day:tokens")


def _statements() -> list[str]:
    return [s.strip() for s in SCHEMA.split(";") if s.strip()]
