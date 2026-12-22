"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different sources.
Recall can return nothing, and then Core must say it does not know.

Provenance (schema version 2): each entry carries a confidence value, set from who wrote it.
Old databases are migrated in place; their rows keep their source and time, and get a
confidence from their author. Nothing is deleted by the migration.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass

TRUSTED_AUTHORS = {"user", "core"}
REPEATS_TO_ACCEPT = 2
WORD = re.compile(r"[a-z0-9]+")
SCHEMA_VERSION = 2

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists and anything else not in TRUSTED_AUTHORS
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two different sources agreed

# "I'm not sure" mode: a recalled fact below this confidence is not stated as fact. Core says so and shows its source.
# Config value: override with MAHIKI_UNSURE_BELOW (0 turns the mode off, 1 treats every fact under full confidence as unsure).
UNSURE_BELOW_DEFAULT = 0.6
UNSURE_ENV = "MAHIKI_UNSURE_BELOW"

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    norm TEXT NOT NULL,
    source TEXT NOT NULL,
    author TEXT NOT NULL,
    created REAL NOT NULL,
    status TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '',
    confidence REAL
);
"""


@dataclass(frozen=True)
class Entry:
    id: int
    text: str
    source: str
    author: str
    status: str  # "accepted" or "candidate"
    created: float = 0.0  # unix time the entry was written
    confidence: float = 1.0  # 0-1, see CONFIDENCE_* above

    def unsure(self, threshold: float = UNSURE_BELOW_DEFAULT) -> bool:
        """True when this fact is below the confidence bar, so it must not be stated as fact."""
        return self.confidence < threshold

    def why(self) -> str:
        """Plain-language provenance: where the fact came from, when, and how sure we are."""
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.created)) if self.created else "unknown time"
        if self.author == "user":
            origin = "you told me this directly"
        elif self.author == "core":
            origin = "I saved this myself"
        else:
            origin = f"it came from {self.source}, which I do not fully trust"
        state = "in use" if self.status == "accepted" else "not used yet, waiting for your OK or a second source"
        return (
            f"#{self.id} \"{self.text}\": {origin}. Saved {when}. "
            f"Confidence {self.confidence:.0%}. {state.capitalize()}."
        )


CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def plain(text: str, limit: int = 300) -> str:
    """One line of plain text for a prompt or a reply: no newlines, no control codes, no double quotes.

    Stored facts come from users, web pages and specialists, so they must not start a new prompt section,
    print terminal codes, or fake the end of a note that quotes them.
    """
    cleaned = CONTROL.sub(" ", str(text))
    cleaned = " ".join(cleaned.split()).replace('"', "'")
    return cleaned[:limit]


def _norm(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


def _confidence_for(author: str) -> float:
    return CONFIDENCE_BY_AUTHOR.get(author, CONFIDENCE_UNTRUSTED)


def load_unsure_below(value: str | None) -> float:
    """Parse the threshold config value. Unset or blank means the default. Anything outside 0-1 is refused."""
    if value is None or not value.strip():
        return UNSURE_BELOW_DEFAULT
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"{UNSURE_ENV} must be a number from 0 to 1, got {value!r}") from None
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{UNSURE_ENV} must be from 0 to 1, got {value!r}")
    return number


class Memory:
    def __init__(self, path: str = ":memory:") -> None:
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        """Bring an older database up to SCHEMA_VERSION. Safe to run more than once."""
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(memory)")}
        if "confidence" not in columns:
            self.db.execute("ALTER TABLE memory ADD COLUMN confidence REAL")
        # Backfill rows written before provenance existed, from the author that wrote them.
        for author, value in CONFIDENCE_BY_AUTHOR.items():
            self.db.execute(
                "UPDATE memory SET confidence = ? WHERE confidence IS NULL AND author = ?", (value, author)
            )
        self.db.execute(
            "UPDATE memory SET confidence = ? WHERE confidence IS NULL", (CONFIDENCE_UNTRUSTED,)
        )
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.db.commit()

    def schema_version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def write(self, text: str, source: str, author: str) -> Entry:
        """Write one fact. The gate decides whether it becomes accepted or stays a candidate."""
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        confidence = _confidence_for(author)
        created = time.time()
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, created, status, source, confidence),
        )
        self.db.commit()
        entry = Entry(cur.lastrowid, text, source, author, status, created, confidence)
        if status == "candidate":
            self._maybe_promote(_norm(text))
        return entry

    def _maybe_promote(self, norm: str) -> None:
        rows = self.db.execute(
            "SELECT id, sources FROM memory WHERE norm = ? AND status = 'candidate'", (norm,)
        ).fetchall()
        distinct = set()
        for r in rows:
            distinct.update(s for s in r["sources"].split("|") if s)
        if len(distinct) >= REPEATS_TO_ACCEPT:
            # Two sources agreeing raises confidence, but never lowers a score that was already higher.
            self.db.execute(
                "UPDATE memory SET status = 'accepted', confidence = MAX(confidence, ?) WHERE norm = ?",
                (CONFIDENCE_CONFIRMED, norm),
            )
            self.db.commit()

    def merge_source(self, entry_id: int, source: str) -> None:
        """Record the same fact seen again from another source, then re-check promotion."""
        row = self.db.execute("SELECT norm, sources FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " SELECT text, norm, ?, author, ?, 'candidate', ?, confidence FROM memory WHERE id = ?",
            (source, time.time(), source, entry_id),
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

    def provenance(self, entry_id: int) -> Entry | None:
        """Where one entry came from, whatever its status. None when it does not exist."""
        r = self.db.execute("SELECT * FROM memory WHERE id = ?", (entry_id,)).fetchone()
        return self._entry(r) if r is not None else None

    @staticmethod
    def _entry(r: sqlite3.Row) -> Entry:
        return Entry(
            r["id"], r["text"], r["source"], r["author"], r["status"], r["created"], r["confidence"]
        )

    def recall(self, query: str, limit: int = 3, min_ratio: float = 0.5) -> list[Entry]:
        """Accepted entries only. At least half the query words must match.

        Returns [] when nothing matches, which is a valid answer. Duplicates of the same text are shown once.
        """
        words = set(WORD.findall(query.lower()))
        if not words:
            return []
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'accepted'").fetchall()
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
            out.append(self._entry(r))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [self._entry(r) for r in rows]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
