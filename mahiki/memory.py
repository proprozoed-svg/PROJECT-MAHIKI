"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different source types
(for example web and a specialist). Two pages of one site are one source.
Recall can return nothing, and then Core must say it does not know.

Provenance (schema version 2): each entry carries a confidence value, set from who wrote it.
Old databases are migrated in place under a lock; their rows keep their source and time, and get
a confidence from their author. Nothing is deleted by the migration.

Corrections (schema version 3): 'correct' replaces wording, 'contradict' marks a fact wrong. Both are
never hard-overwrites: the prior state goes to memory_history first, so 'undo' can step back. A
contradicted fact is not recalled. Deleting a fact also deletes its history.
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
SCHEMA_VERSION = 3
MAX_SHOWN = 300  # characters of fact text shown in a prompt or in 'why'; longer text says how much was cut
COUNTED_SOURCE_TYPES = ("web", "specialist")  # the only types that can confirm a fact together
JOINERS = {"\u200c", "\u200d"}  # zero-width joiners inside Indic words; shown as they are
SAFE_FIELD = re.compile(r"[A-Za-z0-9._:/@-]{1,120}")
STATUS_CONTRADICTED = "contradicted"  # hidden from recall, kept for undo

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists, merged rows and anything else not trusted
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two source types agreed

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

    def why(self) -> str:
        """Plain-language provenance: where the fact came from, when, and how sure we are."""
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.created)) if self.created else "unknown time"
        if self.author == "user":
            origin = "you told me this directly"
        elif self.author == "core":
            origin = "I saved this myself"
        else:
            origin = f"it came from {safe_field(self.source)}, which I do not fully trust"
        if self.status == "accepted":
            state = "in use"
        elif self.status == STATUS_CONTRADICTED:
            state = "marked wrong, not used (you can undo this)"
        else:
            state = "not used yet, waiting for your OK or a second source"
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


class Memory:
    def __init__(self, path: str = ":memory:") -> None:
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete = ON")  # deleted text is overwritten in the file
        self.db.executescript(SCHEMA)
        try:
            self._migrate()
        except Exception:
            self.db.close()  # a refused or failed file must not stay open
            raise
        self.db.execute("DELETE FROM memory_history WHERE memory_id NOT IN (SELECT id FROM memory)")
        self.db.commit()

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
        marked = self.db.execute("SELECT text FROM memory WHERE status = ?", (STATUS_CONTRADICTED,)).fetchall()
        if any(_strict(r["text"]) == key for r in marked):
            return  # you marked this wording wrong: web or specialist repeats must not bring it back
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
        self.db.execute("UPDATE memory SET status = 'accepted' WHERE id = ? AND status = 'candidate'", (entry_id,))
        self.db.commit()

    def forget(self, entry_id: int) -> bool:
        """Delete means delete: the row is gone from search and from storage."""
        if self.db.execute("SELECT 1 FROM memory WHERE id = ?", (entry_id,)).fetchone() is None:
            return False
        # Delete means delete: earlier and later wordings of the same fact go too, so no old wording stays stored.
        group = sorted(self._lineage(entry_id))
        marks = ",".join("?" * len(group))
        self.db.execute(f"DELETE FROM memory WHERE id IN ({marks})", group)
        self.db.execute(f"DELETE FROM memory_history WHERE memory_id IN ({marks})", group)
        self.db.commit()
        return True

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
        """Store the new wording as a new fact, and link the old fact(s) to it.

        The new wording goes through write(), so every gate on write() applies to it too. The old fact and
        its saved copies stay in use until the new wording is accepted; then they are superseded, so only
        one wording is in use. Everything is journaled first.

        Only a trusted author (you or core) can supersede your fact. An untrusted correction is stored as a
        separate candidate and never links to, or replaces, a fact that is already in use.
        """
        r = self._row(entry_id)
        if r["status"] == STATUS_CONTRADICTED:
            raise ValueError("that fact is marked wrong; undo the mark first")
        new_text = new_text.strip()
        if not new_text:
            raise ValueError("empty correction")
        if _strict(new_text) == _strict(r["text"]):
            raise ValueError("the correction is the same as the stored fact")
        new = self.write(new_text, source, author)
        if author not in TRUSTED_AUTHORS:
            return new
        key = _strict(r["text"])
        copies = [
            s for s in self.db.execute("SELECT * FROM memory WHERE status = 'accepted' AND id <> ?", (entry_id,))
            if _strict(s["text"]) == key
        ]
        self._journal(r, "correct", note=str(new.id))
        for c in copies:
            self._journal(c, "copy-of", note=str(new.id))
        if new.status == "accepted":
            for row_id in [entry_id] + [c["id"] for c in copies]:
                self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, row_id))
        self.db.commit()
        return new

    def _reconcile(self) -> None:
        """Supersede: an old wording linked to an accepted replacement is no longer in use.

        Runs before every recall, so a yes on a held correction (which this class does not see directly)
        still leaves only one wording in use. No journal row is written, so undo keeps its meaning.
        """
        ids = [r["id"] for r in self.db.execute(
            "SELECT DISTINCT m.id AS id FROM memory m"
            " JOIN memory_history h ON h.memory_id = m.id"
            " JOIN memory n ON n.id = CAST(h.note AS INTEGER)"
            " WHERE h.action IN ('correct', 'copy-of') AND h.undone_at IS NULL"
            " AND m.status = 'accepted' AND n.status = 'accepted'"
        ).fetchall()]
        if ids:
            marks = ",".join("?" * len(ids))
            self.db.execute(f"UPDATE memory SET status = ? WHERE id IN ({marks})", [STATUS_CONTRADICTED, *ids])
            self.db.commit()

    def _lineage(self, entry_id: int, kinds: tuple[str, ...] = ("correct", "copy-of")) -> set[int]:
        """Every wording linked to this fact by a correction, undone or not, in either direction."""
        adj: dict[int, set[int]] = {}
        marks = ",".join("?" * len(kinds))
        for r in self.db.execute(
            f"SELECT memory_id, note FROM memory_history WHERE action IN ({marks})", kinds
        ).fetchall():
            try:
                a, b = r["memory_id"], int(r["note"])
            except ValueError:
                continue
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        seen, stack = {entry_id}, [entry_id]
        while stack:
            for m in adj.get(stack.pop(), ()):
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        return seen

    def discard(self, entry_id: int) -> bool:
        """'No' on a held or pending wording: delete that wording and every journal row that mentions it.

        Older wordings it superseded come back into use. Nothing of the discarded text is kept.
        """
        row = self.db.execute("SELECT status FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            self.db.execute("DELETE FROM memory_history WHERE memory_id = ?", (entry_id,))
            self.db.commit()
            return False
        if row["status"] == "accepted":
            raise ValueError("that wording is in use; mark it wrong instead of discarding it")
        self.db.execute("DELETE FROM memory WHERE id = ?", (entry_id,))
        self.db.execute("DELETE FROM memory_history WHERE memory_id = ? OR note = ?", (entry_id, str(entry_id)))
        self.db.commit()
        return True

    def contradict(self, entry_id: int, reason: str = "", author: str = "user") -> Entry:
        """Mark a fact as wrong. Copies of the same wording that are in use are marked too, each journaled.

        No free text is stored with the mark: a reason can carry a secret, so `reason` is accepted and dropped.
        """
        if author not in TRUSTED_AUTHORS:
            raise PermissionError("only you can mark a fact wrong")
        r = self._row(entry_id)
        if r["status"] == STATUS_CONTRADICTED:
            return self.provenance(entry_id)
        key = _strict(r["text"])
        siblings = [
            s for s in self.db.execute("SELECT * FROM memory WHERE status = 'accepted' AND id <> ?", (entry_id,))
            if _strict(s["text"]) == key
        ]
        self._journal(r, "contradict")
        self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, entry_id))
        for s in siblings:
            self._journal(s, "contradict", "copy")
            self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, s["id"]))
        self.db.commit()
        return self.provenance(entry_id)

    def undo(self, entry_id: int, author: str = "user") -> Entry:
        """Undo the most recent change to one fact. Each call steps back one change.

        Only one wording in a correction lineage may be in use. So when a wording comes back, every
        other wording of the same lineage that is in use is marked wrong, and journaled.
        """
        if author not in TRUSTED_AUTHORS:
            raise PermissionError("only you can undo a change")
        self._row(entry_id)
        j = self.db.execute(
            "SELECT * FROM memory_history WHERE memory_id = ? AND undone_at IS NULL ORDER BY id DESC LIMIT 1",
            (entry_id,),
        ).fetchone()
        if j is None:
            raise LookupError(f"nothing to undo for #{entry_id}")
        lineage = self._lineage(entry_id, kinds=("correct",))
        self.db.execute(
            "UPDATE memory SET text = ?, norm = ?, source = ?, author = ?, status = ?, confidence = ?,"
            " sources = ? WHERE id = ?",
            (j["old_text"], j["old_norm"], j["old_source"], j["old_author"], j["old_status"],
             j["old_confidence"], j["old_sources"], entry_id),
        )
        if j["action"] == "copy-of" and j["note"].isdigit():
            # A saved copy stays superseded while its replacement is in use: undo never brings back two wordings.
            rep_row = self.db.execute("SELECT status FROM memory WHERE id = ?", (int(j["note"]),)).fetchone()
            if rep_row is not None and rep_row["status"] == "accepted":
                self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, entry_id))
        self.db.execute("UPDATE memory_history SET undone_at = ? WHERE id = ?", (time.time(), j["id"]))
        if j["action"] == "correct" and j["note"].isdigit():
            rep_row = self.db.execute("SELECT * FROM memory WHERE id = ?", (int(j["note"]),)).fetchone()
            if rep_row is not None and rep_row["status"] != STATUS_CONTRADICTED:
                self._journal(rep_row, "contradict", "undo")  # cancels the replacement, held or in use
                self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, rep_row["id"]))
        if j["old_status"] == "accepted":
            for other in sorted(lineage - {entry_id}):
                o = self.db.execute("SELECT * FROM memory WHERE id = ?", (other,)).fetchone()
                if o is not None and o["status"] == "accepted":
                    self._journal(o, "contradict", "undo")
                    self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, other))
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
        self._reconcile()
        words = set(_norm(query).split())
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
