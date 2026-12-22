"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different source types
(for example web and a specialist). Two pages of one site are one source.
Recall can return nothing, and then Core must say it does not know.

Provenance (schema version 2): each entry carries a confidence value, set from who wrote it.
Old databases are migrated in place under a lock; their rows keep their source and time, and get
a confidence from their author. Nothing is deleted by the migration.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass

TRUSTED_AUTHORS = {"user", "core"}
MERGED_AUTHOR = "merged"  # rows added by merge_source are never trusted, whoever merged them
REPEATS_TO_ACCEPT = 2
SCHEMA_VERSION = 2
MAX_SHOWN = 300  # characters of fact text shown in a prompt or in 'why'; longer text says how much was cut
COUNTED_SOURCE_TYPES = ("web", "specialist")  # the only types that can confirm a fact together
JOINERS = {"\u200c", "\u200d"}  # zero-width joiners inside Indic words; shown as they are
SAFE_FIELD = re.compile(r"[A-Za-z0-9._:/@-]{1,120}")

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists, merged rows and anything else not trusted
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two source types agreed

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

# Characters that must never appear raw in a prompt or a terminal: controls, format marks, line and paragraph separators.
_ESCAPED_CATEGORIES = {"Cc", "Cf", "Zl", "Zp", "Cs"}


class MemoryFormatError(RuntimeError):
    """The file was written by a newer build. It is refused, not rewritten."""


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
            origin = f"it came from {safe_field(self.source)}, which I do not fully trust"
        state = "in use" if self.status == "accepted" else "not used yet, waiting for your OK or a second source"
        return (
            f"#{self.id} {safe_text(self.text)}: {origin}. Saved {when}. "
            f"Confidence {self.confidence:.0%}. {state.capitalize()}."
        )


def safe_text(text: str, cap: int = MAX_SHOWN) -> str:
    """Show stored text as one quoted, escaped string, so it cannot start a new line or close a bracket.

    Text longer than cap is cut, and the cut is stated, so a final 'but never on Sunday' cannot vanish.
    """
    cut = max(0, len(text) - cap)
    body = json.dumps(text[:cap], ensure_ascii=False)[1:-1]  # escapes quotes, backslashes and newlines
    out = []
    for ch in body:
        if unicodedata.category(ch) in _ESCAPED_CATEGORIES and ch not in JOINERS:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    note = f" [cut: {cut} more characters]" if cut else ""
    return '"' + "".join(out) + '"' + note


def safe_field(value: str) -> str:
    """Plain words stay as they are; anything else is quoted and escaped like safe_text."""
    return value if SAFE_FIELD.fullmatch(value) else safe_text(value, 120)


MAX_ENTRY_ID_DIGITS = 15  # SQLite row ids are 64-bit; a longer number cannot be a stored fact


def parse_entry_id(digits: str) -> int | None:
    """'#<digits>' from a user message -> an id to look up, or None when it cannot be one."""
    if not digits.isdigit() or len(digits) > MAX_ENTRY_ID_DIGITS:
        return None
    return int(digits)


def _norm(text: str) -> str:
    """Search key: Unicode-aware, case-folded, punctuation and spaces become word breaks.

    Keeps letters and combining marks of every script, so Hindi words stay words.
    """
    out = []
    for ch in unicodedata.normalize("NFKC", text).casefold():
        cat = unicodedata.category(ch)
        out.append(" " if cat[0] in "PZ" or cat == "Cc" else ch)
    return " ".join("".join(out).split())


def _strict(text: str) -> str:
    """Promotion key: only case and spacing are ignored. '1.5 mg', '1-5 mg' and '10² mg' stay different."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def source_type(source: str) -> str:
    """'web:site-a' -> 'web'. Two sites of one type are still one independent source.

    Only the fixed list in COUNTED_SOURCE_TYPES can confirm a fact. Anything else is 'other',
    which never counts as a second source, so 'http:' and 'https:' cannot pass for two.
    """
    head = source.split(":", 1)[0].strip().lower()
    return head if head in COUNTED_SOURCE_TYPES else "other"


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
        try:
            self._migrate()
        except Exception:
            self.db.close()  # a refused or failed file must not stay open
            raise

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        """Bring an older database up to SCHEMA_VERSION. Runs under a write lock, so two openers cannot race."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise MemoryFormatError(f"memory file is schema {version}; this build knows {SCHEMA_VERSION}")
            columns = {r["name"] for r in self.db.execute("PRAGMA table_info(memory)")}
            if "confidence" not in columns:
                self.db.execute("ALTER TABLE memory ADD COLUMN confidence REAL")
            if version < SCHEMA_VERSION:
                # Older rows: trusted authors first, then rows accepted by two sources, then the rest.
                for author, value in CONFIDENCE_BY_AUTHOR.items():
                    self.db.execute(
                        "UPDATE memory SET confidence = ? WHERE confidence IS NULL AND author = ?", (value, author)
                    )
                self.db.execute(
                    "UPDATE memory SET confidence = ? WHERE confidence IS NULL AND status = 'accepted'",
                    (CONFIDENCE_CONFIRMED,),
                )
                self.db.execute(
                    "UPDATE memory SET confidence = ? WHERE confidence IS NULL", (CONFIDENCE_UNTRUSTED,)
                )
                # The old search key dropped every non-Latin letter, so rebuild it for all rows.
                for r in self.db.execute("SELECT id, text FROM memory").fetchall():
                    self.db.execute("UPDATE memory SET norm = ? WHERE id = ?", (_norm(r["text"]), r["id"]))
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def schema_version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def write(self, text: str, source: str, author: str) -> Entry:
        """Write one fact. The gate decides whether it becomes accepted or stays a candidate."""
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        if status == "candidate" and source.split(":", 1)[0].strip().lower() in TRUSTED_AUTHORS:
            # An untrusted writer must not label its text as yours or as the core's.
            raise ValueError("untrusted writers may not use the user or core source label")
        confidence = _confidence_for(author)
        created = time.time()
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, created, status, source_type(source), confidence),
        )
        self.db.commit()
        entry = Entry(cur.lastrowid, text, source, author, status, created, confidence)
        if status == "candidate":
            self._maybe_promote(text)
        return entry

    def _maybe_promote(self, text: str) -> None:
        key = _strict(text)
        if not any(ch.isalnum() for ch in key):
            return  # nothing to compare, so never promote on it
        rows = self.db.execute("SELECT id, text, source FROM memory WHERE status = 'candidate'").fetchall()
        matching = [r for r in rows if _strict(r["text"]) == key]
        types = {source_type(r["source"]) for r in matching} - {"other"}
        if len(types) >= REPEATS_TO_ACCEPT:
            # Two source types agreeing raises confidence, but never lowers a score that was already higher.
            for r in matching:
                self.db.execute(
                    "UPDATE memory SET status = 'accepted', confidence = MAX(confidence, ?)"
                    " WHERE id = ? AND status = 'candidate'",
                    (CONFIDENCE_CONFIRMED, r["id"]),
                )
            self.db.commit()

    def merge_source(self, entry_id: int, source: str) -> None:
        """Record the same fact seen again from another source, then re-check promotion.

        The new row is always untrusted, even when it copies one of your own facts.
        """
        if source.split(":", 1)[0].strip().lower() in TRUSTED_AUTHORS:
            raise ValueError("untrusted writers may not use the user or core source label")
        row = self.db.execute("SELECT text FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " SELECT text, norm, ?, ?, ?, 'candidate', ?, ? FROM memory WHERE id = ?",
            (source, MERGED_AUTHOR, time.time(), source_type(source), _confidence_for(MERGED_AUTHOR), entry_id),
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

    def still_unsure(self, entry_id: int, threshold: float) -> Entry | None:
        """The fact as it is now, if it still exists, is still accepted and is still below the bar.

        None when it was deleted, raised above the bar, or an accepted copy with the same text is above the bar.
        """
        e = self.provenance(entry_id)
        if e is None or e.status != "accepted" or not e.unsure(threshold):
            return None
        key = _strict(e.text)  # same rule as promotion: '5' and '-5' are different facts
        rows = self.db.execute(
            "SELECT text FROM memory WHERE status = 'accepted' AND confidence >= ?", (threshold,)
        ).fetchall()
        raised = any(_strict(r["text"]) == key for r in rows)
        return None if raised else e

    def provenance(self, entry_id: int) -> Entry | None:
        """Where one entry came from, whatever its status. None when it does not exist."""
        r = self.db.execute("SELECT * FROM memory WHERE id = ?", (entry_id,)).fetchone()
        return self._entry(r) if r is not None else None

    @staticmethod
    def _entry(r: sqlite3.Row) -> Entry:
        confidence = r["confidence"]
        if confidence is None:  # a row written by an older build after the upgrade: never show a blank
            if r["status"] == "accepted" and r["author"] not in TRUSTED_AUTHORS:
                confidence = CONFIDENCE_CONFIRMED
            else:
                confidence = _confidence_for(r["author"])
        return Entry(r["id"], r["text"], r["source"], r["author"], r["status"], r["created"], confidence)

    def recall(self, query: str, limit: int = 3, min_ratio: float = 0.5) -> list[Entry]:
        """Accepted entries only. At least half the query words must match.

        Returns [] when nothing matches, which is a valid answer. Duplicates of the same text are shown once.
        """
        words = set(_norm(query).split())
        if not words:
            return []
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'accepted'").fetchall()
        scored = []
        for r in rows:
            ratio = len(words & set(r["norm"].split())) / len(words)
            if ratio >= min_ratio:
                scored.append((ratio, r["id"], r))
        # Highest confidence first among equal matches, so a copy you saved yourself wins over an older web copy.
        scored.sort(key=lambda x: (-x[0], -self._entry(x[2]).confidence, x[1]))
        out, seen = [], set()
        for _, _, r in scored:
            key = _strict(r["text"])
            if key in seen:
                continue
            seen.add(key)
            out.append(self._entry(r))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [self._entry(r) for r in rows]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
