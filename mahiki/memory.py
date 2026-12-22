"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different sources.
Recall can return nothing, and then Core must say it does not know.

Provenance (schema version 2): each entry carries a confidence value, set from who wrote it.
Old databases are migrated in place; their rows keep their source and time, and get a
confidence from their author. Nothing is deleted by the migration.

Corrections (schema version 3): 'correct' replaces wording, 'contradict' marks a fact wrong. Both are
never hard-overwrites: the prior state goes to memory_history first, so 'undo' can step back. A
contradicted fact is not recalled. Deleting a fact also deletes its history.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass

TRUSTED_AUTHORS = {"user", "core"}
REPEATS_TO_ACCEPT = 2
WORD = re.compile(r"[a-z0-9]+")
SCHEMA_VERSION = 3
STATUS_CONTRADICTED = "contradicted"  # hidden from recall, kept for undo

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists and anything else not in TRUSTED_AUTHORS
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two different sources agreed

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
-- Journal of changes. Each row is the state of one entry BEFORE a correction or a contradiction.
-- Nothing is overwritten without a row here first; undo restores from these rows.
CREATE TABLE IF NOT EXISTS memory_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL,
    changed_at REAL NOT NULL,
    action TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    old_text TEXT NOT NULL,
    old_norm TEXT NOT NULL,
    old_source TEXT NOT NULL,
    old_author TEXT NOT NULL,
    old_status TEXT NOT NULL,
    old_sources TEXT NOT NULL DEFAULT '',
    old_confidence REAL,
    undone_at REAL
);
CREATE INDEX IF NOT EXISTS memory_history_by_entry ON memory_history (memory_id, id);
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

    def why(self) -> str:
        """Plain-language provenance: where the fact came from, when, and how sure we are."""
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.created)) if self.created else "unknown time"
        if self.author == "user":
            origin = "you told me this directly"
        elif self.author == "core":
            origin = "I saved this myself"
        else:
            origin = f"it came from {self.source}, which I do not fully trust"
        if self.status == "accepted":
            state = "in use"
        elif self.status == STATUS_CONTRADICTED:
            state = "marked wrong, not used (you can undo this)"
        else:
            state = "not used yet, waiting for your OK or a second source"
        return (
            f"#{self.id} \"{self.text}\": {origin}. Saved {when}. "
            f"Confidence {self.confidence:.0%}. {state.capitalize()}."
        )


def _norm(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


def _confidence_for(author: str) -> float:
    return CONFIDENCE_BY_AUTHOR.get(author, CONFIDENCE_UNTRUSTED)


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
        self.db.execute("DELETE FROM memory_history WHERE memory_id = ?", (entry_id,))
        self.db.commit()
        return cur.rowcount == 1

    # --- corrections: nothing is hard-overwritten; every change keeps the prior state for undo ---

    def _journal(self, r: sqlite3.Row, action: str, note: str = "") -> None:
        self.db.execute(
            "INSERT INTO memory_history (memory_id, changed_at, action, note, old_text, old_norm,"
            " old_source, old_author, old_status, old_sources, old_confidence)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (r["id"], time.time(), action, note, r["text"], r["norm"], r["source"], r["author"],
             r["status"], r["sources"], r["confidence"]),
        )

    def _row(self, entry_id: int) -> sqlite3.Row:
        r = self.db.execute("SELECT * FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if r is None:
            raise KeyError(f"no stored fact #{entry_id}")
        return r

    def correct(self, entry_id: int, new_text: str, source: str = "user", author: str = "user") -> Entry:
        """Replace the wording of a fact. The old wording goes to the journal, so undo can bring it back.

        The gate still applies: a correction from an untrusted author starts as a candidate.
        """
        new_text = new_text.strip()
        if not new_text:
            raise ValueError("empty correction")
        r = self._row(entry_id)
        if _norm(new_text) == r["norm"]:
            raise ValueError("the correction is the same as the stored fact")
        self._journal(r, "correct")
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        self.db.execute(
            "UPDATE memory SET text = ?, norm = ?, source = ?, author = ?, status = ?, confidence = ?,"
            " sources = ? WHERE id = ?",
            (new_text, _norm(new_text), source, author, status, _confidence_for(author), source, entry_id),
        )
        self.db.commit()
        if status == "candidate":
            self._maybe_promote(_norm(new_text))
        return self.provenance(entry_id)

    def contradict(self, entry_id: int, reason: str = "") -> Entry:
        """Mark a fact as wrong. It stops being recalled as truth but stays in storage for undo."""
        r = self._row(entry_id)
        if r["status"] == STATUS_CONTRADICTED:
            return self.provenance(entry_id)
        self._journal(r, "contradict", reason.strip())
        self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, entry_id))
        self.db.commit()
        return self.provenance(entry_id)

    def undo(self, entry_id: int) -> Entry:
        """Undo the most recent change to one fact by restoring its journaled state.

        Each call steps back one change. The undone journal row is kept, marked with the time it was undone.
        """
        self._row(entry_id)
        j = self.db.execute(
            "SELECT * FROM memory_history WHERE memory_id = ? AND undone_at IS NULL ORDER BY id DESC LIMIT 1",
            (entry_id,),
        ).fetchone()
        if j is None:
            raise LookupError(f"nothing to undo for #{entry_id}")
        self.db.execute(
            "UPDATE memory SET text = ?, norm = ?, source = ?, author = ?, status = ?, confidence = ?,"
            " sources = ? WHERE id = ?",
            (j["old_text"], j["old_norm"], j["old_source"], j["old_author"], j["old_status"],
             j["old_confidence"], j["old_sources"], entry_id),
        )
        self.db.execute("UPDATE memory_history SET undone_at = ? WHERE id = ?", (time.time(), j["id"]))
        self.db.commit()
        return self.provenance(entry_id)

    def history(self, entry_id: int) -> list[dict]:
        """Every recorded change to one fact, oldest first. Undone changes stay listed, marked as undone."""
        rows = self.db.execute(
            "SELECT * FROM memory_history WHERE memory_id = ? ORDER BY id", (entry_id,)
        ).fetchall()
        return [
            {
                "changed_at": r["changed_at"],
                "action": r["action"],
                "note": r["note"],
                "old_text": r["old_text"],
                "old_status": r["old_status"],
                "undone": r["undone_at"] is not None,
            }
            for r in rows
        ]

    def contradicted(self) -> list[Entry]:
        """Facts marked wrong. Not recalled, but still here so you can undo the mark."""
        rows = self.db.execute(
            "SELECT * FROM memory WHERE status = ? ORDER BY id", (STATUS_CONTRADICTED,)
        ).fetchall()
        return [self._entry(r) for r in rows]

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
