"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different source types (for
example web and a specialist). Two pages of one site, or two sites, are one source type.
Recall can return nothing, and then Core must say it does not know.
"""
from __future__ import annotations

import sqlite3
import time
import unicodedata
from dataclasses import dataclass

from .dbcheck import refuse_planted

TRUSTED_AUTHORS = {"user", "core"}
MERGED_AUTHOR = "merged"  # rows added by merge_source are never trusted, whoever merged them
COUNTED_SOURCE_TYPES = ("web", "specialist")  # the only types that can confirm a fact together
REPEATS_TO_ACCEPT = 2  # from two different source TYPES, e.g. web and specialist
STALE_AFTER_S = 180 * 24 * 3600


def source_type(source: str) -> str:
    """'web:site-a' -> 'web'. Two sites of one type are still one independent source. A type that is not in
    COUNTED_SOURCE_TYPES never confirms anything, so 'http:' and 'https:' cannot pass for two sources."""
    head = _label(source)
    return head if head in COUNTED_SOURCE_TYPES else "other"


def _label(source: str) -> str:
    return source.split(":", 1)[0].strip().lower()


def _refuse_trusted_label(source: str) -> None:
    if _label(source) in TRUSTED_AUTHORS:
        raise ValueError("an untrusted writer may not use the user or core source label")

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
    """Search key. Keeps the letters and combining marks of every script, so Hindi words stay words; punctuation
    and control characters become word breaks."""
    out = []
    for ch in unicodedata.normalize("NFKC", text).casefold():
        category = unicodedata.category(ch)
        out.append(" " if category[0] in "PZ" or category == "Cc" else ch)
    return " ".join("".join(out).split())


def _strict(text: str) -> str:
    """Are two facts the same? Only case and spacing are ignored: '1.5 mg', '1-5 mg' and '10² mg' stay different."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


class Memory:
    def __init__(self, path: str = ":memory:", clock=time.time) -> None:
        self.db = sqlite3.connect(path, check_same_thread=False)  # callers serialize access with a lock
        refuse_planted(self.db, "memory.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.clock = clock
        # Older builds dropped every non-Latin letter from the search key, so unrelated Hindi facts shared one.
        stale = [(_norm(r["text"]), r["id"]) for r in self.db.execute("SELECT id, text, norm FROM memory")
                 if r["norm"] != _norm(r["text"])]
        if stale:
            self.db.executemany("UPDATE memory SET norm = ? WHERE id = ?", stale)
            self.db.commit()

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
        if status == "candidate":
            _refuse_trusted_label(source)
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, self.clock(), status, source),
        )
        self.db.commit()
        entry = Entry(cur.lastrowid, text, source, author, status)
        if status == "candidate":
            self._maybe_promote(text)
        return entry

    def _maybe_promote(self, text: str) -> None:
        """Accept a candidate that two source types state in the same words."""
        key = _strict(text)
        if not any(ch.isalnum() for ch in key):
            return  # nothing to compare
        rows = self.db.execute("SELECT id, text, source FROM memory WHERE status = 'candidate'").fetchall()
        same = [r for r in rows if _strict(r["text"]) == key]
        if len({source_type(r["source"]) for r in same} - {"other"}) >= REPEATS_TO_ACCEPT:
            self.db.executemany("UPDATE memory SET status = 'accepted' WHERE id = ? AND status = 'candidate'",
                                [(r["id"],) for r in same])
            self.db.commit()

    def merge_source(self, entry_id: int, source: str) -> None:
        """Record the same fact seen again from another source, then re-check promotion. The new row is
        never trusted, even when it copies one of your own facts."""
        _refuse_trusted_label(source)
        row = self.db.execute("SELECT text FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources)"
            " SELECT text, norm, ?, ?, ?, 'candidate', ? FROM memory WHERE id = ?",
            (source, MERGED_AUTHOR, self.clock(), source, entry_id),
        )
        self.db.commit()
        self._maybe_promote(row["text"])

    def accept(self, entry_id: int) -> None:
        """Your explicit OK on a candidate."""
        self.db.execute("UPDATE memory SET status = 'accepted' WHERE id = ?", (entry_id,))
        self.db.commit()

    def forget(self, entry_id: int) -> bool:
        """Delete means delete: the row is gone from search and from storage."""
        cur = self.db.execute("DELETE FROM memory WHERE id = ?", (entry_id,))
        self.db.commit()
        return cur.rowcount == 1

    def exists(self, entry_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM memory WHERE id = ?", (entry_id,)).fetchone() is not None

    def recall(self, query: str, limit: int = 3, min_ratio: float = 0.5) -> list[Entry]:
        """Accepted entries only. At least half the query words must match.

        Returns [] when nothing matches, which is a valid answer. Duplicates of the same text are shown once.
        """
        words = set(_norm(query).split())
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
            key = _strict(r["text"])
            if key in seen:
                continue
            seen.add(key)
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
