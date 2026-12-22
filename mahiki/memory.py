"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different sources.
Recall can return nothing, and then Core must say it does not know.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass

from .dbcheck import refuse_planted

TRUSTED_AUTHORS = {"user", "core"}
REPEATS_TO_ACCEPT = 2  # from two different source TYPES, e.g. web and specialist
STALE_AFTER_S = 180 * 24 * 3600
WORD = re.compile(r"[a-z0-9]+")


def source_type(source: str) -> str:
    """'web:site-a' -> 'web'. Two sites of one type are still one independent source."""
    return source.split(":", 1)[0].strip().lower()

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    norm TEXT NOT NULL,
    source TEXT NOT NULL,
    author TEXT NOT NULL,
    created REAL NOT NULL,
    status TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT ''
);
"""


MAX_MEMORY_ENTRIES = 2_000  # per user, candidates and accepted together


class MemoryFull(ValueError):
    """The user's memory is at its cap. Forget something first."""


@dataclass(frozen=True)
class Entry:
    id: int
    text: str
    source: str
    author: str
    status: str  # "accepted" or "candidate"
    stale: bool = False  # older than STALE_AFTER_S: check it before relying on it


def _norm(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


class Memory:
    def __init__(self, path: str = ":memory:", clock=time.time) -> None:
        self.db = sqlite3.connect(path, check_same_thread=False)  # callers serialize access with a lock
        refuse_planted(self.db, "memory.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.clock = clock

    def close(self) -> None:
        self.db.close()

    def write(self, text: str, source: str, author: str) -> Entry:
        """Write one fact. The gate decides whether it becomes accepted or stays a candidate."""
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        if self.count() >= MAX_MEMORY_ENTRIES:
            raise MemoryFull(f"memory is full ({MAX_MEMORY_ENTRIES} facts); forget some first")
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, self.clock(), status, source),
        )
        self.db.commit()
        entry = Entry(cur.lastrowid, text, source, author, status)
        if status == "candidate":
            self._maybe_promote(_norm(text))
        return entry

    def _maybe_promote(self, norm: str) -> None:
        rows = self.db.execute(
            "SELECT id, sources FROM memory WHERE norm = ? AND status = 'candidate'", (norm,)
        ).fetchall()
        types = {source_type(r["sources"]) for r in rows if r["sources"]}
        if len(types) >= REPEATS_TO_ACCEPT:
            self.db.execute("UPDATE memory SET status = 'accepted' WHERE norm = ?", (norm,))
            self.db.commit()

    def merge_source(self, entry_id: int, source: str) -> None:
        """Record the same fact seen again from another source, then re-check promotion."""
        row = self.db.execute("SELECT norm, sources FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources)"
            " SELECT text, norm, ?, author, ?, 'candidate', ? FROM memory WHERE id = ?",
            (source, self.clock(), source, entry_id),
        )
        self.db.commit()
        self._maybe_promote(row["norm"])

    def accept(self, entry_id: int) -> None:
        """Your explicit OK on a candidate."""
        self.db.execute("UPDATE memory SET status = 'accepted' WHERE id = ?", (entry_id,))
        self.db.commit()

    def forget(self, entry_id: int) -> bool:
        """Delete means delete: the row is gone from search and from storage."""
        cur = self.db.execute("DELETE FROM memory WHERE id = ?", (entry_id,))
        self.db.commit()
        return cur.rowcount == 1

    def recall(self, query: str, limit: int = 3, min_ratio: float = 0.5) -> list[Entry]:
        """Accepted entries only. At least half the query words must match.

        Returns [] when nothing matches, which is a valid answer. Duplicates of the same text are shown once.
        """
        words = set(WORD.findall(query.lower()))
        if not words:
            return []
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'accepted'").fetchall()
        now = self.clock()
        scored = []
        for r in rows:
            ratio = len(words & set(r["norm"].split())) / len(words)
            if ratio >= min_ratio:
                scored.append((ratio, r["id"], r))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out, seen = [], set()
        for _, _, r in scored:
            if r["norm"] in seen:
                continue
            seen.add(r["norm"])
            stale = now - r["created"] > STALE_AFTER_S
            out.append(Entry(r["id"], r["text"], r["source"], r["author"], r["status"], stale))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [Entry(r["id"], r["text"], r["source"], r["author"], r["status"]) for r in rows]

    def accepted_all(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'accepted' ORDER BY id").fetchall()
        return [Entry(r["id"], r["text"], r["source"], r["author"], r["status"]) for r in rows]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
