"""Memory with a write gate, provenance and a consent gate for sensitive facts.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different source types
(for example web and a specialist). Two pages of one site are one source.
Recall can return nothing, and then Core must say it does not know.

Provenance (schema version 2): each entry carries a confidence value, set from who wrote it.
Old databases are migrated in place under a lock; their rows keep their source and time, and get
a confidence from their author. Nothing is deleted by the migration.

Consent gate: a health or money fact is held as "pending_consent". It is never recalled, promoted or
merged until you answer True. False removes every copy of that fact. Credentials (passwords, PINs,
OTPs, API keys, tokens, card numbers, user:pass@ URLs) are refused and never stored, even after a yes.
Detection is keyword and pattern based: it can miss a sensitive fact that uses none of the words,
and it can hold a harmless one.

Corrections (schema version 3): 'correct' replaces wording, 'contradict' marks a fact wrong. Both are
never hard-overwrites: the prior state goes to memory_history first, so 'undo' can step back. A
contradicted fact is not recalled. Deleting a fact also deletes its history.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .dbcheck import refuse_planted

TRUSTED_AUTHORS = {"user", "core"}
MERGED_AUTHOR = "merged"  # rows added by merge_source are never trusted, whoever merged them
REPEATS_TO_ACCEPT = 2
PENDING = "pending_consent"
MEMORY_TASK = "memory"  # task id passed to the approver, same shape as gateway approvals
MAX_TEXT = 1000  # memories are short facts; longer text is refused
MAX_SOURCE = 300
MAX_HELD_UNTRUSTED = 50  # held questions that web pages or specialists may queue, in all
MAX_HELD_UNTRUSTED_PER_SITE = 10
SCHEMA_VERSION = 3
MAX_MEMORY_ENTRIES = 2_000  # per user, every status together
STALE_AFTER_S = 180 * 24 * 3600
MAX_SHOWN = 300  # characters of fact text shown in a prompt or in 'why'; longer text says how much was cut
COUNTED_SOURCE_TYPES = ("web", "specialist")  # the only types that can confirm a fact together
JOINERS = {"\u200c", "\u200d"}  # zero-width joiners inside Indic words; shown as they are
SAFE_FIELD = re.compile(r"[A-Za-z0-9._:/@-]{1,120}")
STATUS_CONTRADICTED = "contradicted"  # hidden from recall, kept for undo

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists, merged rows and anything else not trusted
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two source types agreed

# Approver(task_id, tool, args) -> True only on an explicit human yes (same contract as gateway.Approver)
Approver = Callable[[str, str, dict[str, Any]], bool]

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
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ο": "o", "α": "a", "ν": "v", "ρ": "p", "τ": "t", "ı": "i",
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X",
})
_FILLERS = {"\u3164", "\u115f", "\u1160", "\u2800"}  # Hangul and Braille fillers: invisible, used to split words


class MemoryFull(ValueError):
    """The user's memory is at its cap. Forget something first."""


class MemoryFormatError(RuntimeError):
    """The file was written by a newer build. It is refused, not rewritten."""


class CredentialRefused(ValueError):
    """Raised for text or a source that looks like a credential. It is never stored, even with consent.
    The message never repeats the text."""


@dataclass(frozen=True)
class Entry:
    id: int
    text: str
    source: str
    author: str
    status: str  # "accepted", "candidate" or "pending_consent"
    created: float = 0.0  # unix time the entry was written
    confidence: float = 1.0  # 0-1, see CONFIDENCE_* above
    stale: bool = False  # older than STALE_AFTER_S: check it before relying on it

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
        if self.status == "accepted":
            state = "in use"
        elif self.status == PENDING:
            state = "waiting for your yes or no before I keep it"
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
    This key is loose on purpose (for recall only). It never decides a promotion.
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

def _site_key(source: str) -> str:
    """Host-level key used only to cap how many questions one site can queue."""
    s = unicodedata.normalize("NFKC", source).casefold().strip()
    kind, _, rest = s.partition(":")
    rest = rest.replace("\\", "/")
    if "//" in rest:
        rest = rest.split("//", 1)[1]
    host = re.split(r"[/?#|]", rest, maxsplit=1)[0]
    host = host.rsplit("@", 1)[-1]  # drop user info
    host = re.sub(r":\d+$", "", host).rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return f"{kind}:{host or s}"


def _confidence_for(author: str) -> float:
    return CONFIDENCE_BY_AUTHOR.get(author, CONFIDENCE_UNTRUSTED)


# ---- sensitive-category detection -------------------------------------------------------------

_CREDENTIAL = [
    r"pass(word|wd|phrase|code|key)",    # substring: 'mypassword', 'dbPassword', 'password1'
    r"\bpwd\b",
    r"\bmpin\b",
    r"\bpins?\b",
    r"\botps?\b",
    r"\bcvv\b",
    r"\bcvc\b",
    r"\bsecrets?\b",
    r"\bapi[ -]?keys?\b",
    r"\btokens?\b",
    r"\bprivate key\b",
    r"\b2fa\b",
    r"\bone[- ]time (code|password)\b",
    r"\bsecurity (code|question|answer)\b",
    r"(?:\d[ .-]?){12,18}\d",                    # card-number shaped digit runs, with spaces, dots or dashes
]
_USERINFO = re.compile(r"\w+://[^\s/@]*:[^\s/@]+@")  # user:pass@ in a URL; checked before camelCase splitting
_KEY_SHAPE = re.compile(r"\b(sk|pk|ghp|gho|AKIA)[-_A-Za-z0-9]{12,}")  # checked on text with underscores intact
_HEALTH = [
    r"\b(diagnos\w*|medicat\w*|medicines?|prescri\w*|tablets?|diabet\w*|asthma|allerg\w*|surger\w*|"
    r"hospital\w*|doctor|dr|pregnan\w*|cancer|depress\w*|anxiety|therap\w*|disease|illness|sick|"
    r"injur\w*|hiv|thyroid|migraine|insulin|dosage|bimar\w*|dawai|dawa|blood (pressure|sugar|group|test)|mg)\b",
]
_MONEY = [
    r"\b(bank|accounts?|salary|income|loans?|debts?|owe[sd]?|emi|upi|ifsc|credit cards?|debit cards?|"
    r"savings|net worth|rent|invest\w*|rupees?|dollars?|inr|usd|rs|tankhwah|hazaar|paisa|paise|udhaar|karza)\b",
    r"[₹$€£]\s?\d",
    r"\d[\d,.]*\s?(rs|rupees|inr|usd|dollars|k|lakhs?|crores?)\b",
]
# Devanagari words: plain substring match on NFKC text, because \b does not work next to vowel signs.
_PLAIN_CREDENTIAL = tuple(unicodedata.normalize("NFKC", w) for w in ("पासवर्ड", "ओटीपी", "पिन"))
_PLAIN_HEALTH = tuple(unicodedata.normalize("NFKC", w) for w in
                      ("मधुमेह", "बीमार", "दवा", "दवाई", "डॉक्टर", "अस्पताल", "कैंसर", "बुखार"))
_PLAIN_MONEY = tuple(unicodedata.normalize("NFKC", w) for w in
                     ("तनख्वाह", "वेतन", "पैसे", "पैसा", "कर्ज", "उधार", "बैंक", "रुपये", "रुपए", "लाख"))

_CREDENTIAL_RE = [re.compile(p, re.IGNORECASE) for p in _CREDENTIAL]
_SENSITIVE_RE = {
    "health": [re.compile(p, re.IGNORECASE) for p in _HEALTH],
    "money": [re.compile(p, re.IGNORECASE) for p in _MONEY],
}
_CAMEL_BREAK = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")


def _clean(text: str) -> str:
    """Fold full-width and compatibility forms, drop invisible format characters and fillers,
    map Cyrillic and Greek lookalikes."""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf" and ch not in _FILLERS)
    return t.translate(_CONFUSABLES)


def _latin_form(plain: str) -> str:
    """For the Latin patterns: no accents or variation selectors, camelCase and letter/digit joins split,
    underscores as spaces."""
    t = "".join(ch for ch in unicodedata.normalize("NFKD", plain)
                if unicodedata.category(ch) not in ("Mn", "Me", "Cf"))
    t = _CAMEL_BREAK.sub(" ", t)
    return t.replace("_", " ")


def _has_mixed_token(t: str) -> bool:
    """A long random-looking token with both letters and digits (linear scan, no lookahead)."""
    return any(any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok)
               for tok in re.findall(r"[A-Za-z0-9]{20,}", t))


def classify(text: str) -> str | None:
    """Return "credential", "health", "money" or None. A credential match wins over the others."""
    plain = _clean(text)
    latin = _latin_form(plain)
    if (_KEY_SHAPE.search(plain) or _USERINFO.search(plain) or _has_mixed_token(plain)
            or any(r.search(latin) for r in _CREDENTIAL_RE)
            or any(w in plain for w in _PLAIN_CREDENTIAL)):
        return "credential"
    for name, patterns in _SENSITIVE_RE.items():
        if any(r.search(latin) for r in patterns):
            return name
    if any(w in plain for w in _PLAIN_HEALTH):
        return "health"
    if any(w in plain for w in _PLAIN_MONEY):
        return "money"
    return None


def _entry_from_row(r: sqlite3.Row) -> Entry:
    confidence = r["confidence"]
    if confidence is None:  # a row written by an older build after the upgrade: never show a blank
        if r["status"] == "accepted" and r["author"] not in TRUSTED_AUTHORS:
            confidence = CONFIDENCE_CONFIRMED
        else:
            confidence = _confidence_for(r["author"])
    return Entry(r["id"], r["text"], r["source"], r["author"], r["status"], r["created"], confidence)


LINK_KINDS = ("correct", "copy-of", "correct-held")  # every journal link that ties wordings of one fact together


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
    _entry = staticmethod(_entry_from_row)  # the name used by the correction code

    def __init__(self, path: str = ":memory:", clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        if path != ":memory:":
            # Created owner-only, without changing the umask: other threads of the server create files too.
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        self.db = sqlite3.connect(path, check_same_thread=False)  # callers serialize access with a lock
        try:
            refuse_planted(self.db, "memory.db")  # before any write
        except Exception:
            self.db.close()
            raise
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete = ON")  # deleted text is overwritten, not left in the file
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
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            # Older builds dropped every non-Latin letter from the search key, so unrelated Hindi facts shared one.
            for r in self.db.execute("SELECT id, text, norm FROM memory").fetchall():
                if r["norm"] != _norm(r["text"]):
                    self.db.execute("UPDATE memory SET norm = ? WHERE id = ?", (_norm(r["text"]), r["id"]))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def schema_version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def write(self, text: str, source: str, author: str, approver: Approver | None = None) -> Entry:
        """Write one fact. The gate decides whether it becomes accepted or stays a candidate.

        A sensitive fact (health, money) is held as pending_consent unless approver says True right now.
        The approver gets the text, so it can show you exactly what it approves.
        A credential, in the text or in the source, is refused and nothing is stored.
        """
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        self._check_room()
        if len(text) > MAX_TEXT:
            raise ValueError(f"memory is longer than {MAX_TEXT} characters")
        if len(source) > MAX_SOURCE:
            raise ValueError(f"source is longer than {MAX_SOURCE} characters")
        if classify(source) == "credential":
            raise CredentialRefused("the source looks like a credential: Mahiki never stores those")
        category = classify(text)
        if category == "credential":
            raise CredentialRefused("looks like a credential: Mahiki never stores those")
        if category is not None:
            said_yes = approver is not None and approver(
                MEMORY_TASK, "memory.write", {"category": category, "source": source, "text": text}
            ) is True
            if not said_yes:
                return self._hold(text, source, author)
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        if status == "candidate" and source.split(":", 1)[0].strip().lower() in TRUSTED_AUTHORS:
            # An untrusted writer must not label its text as yours or as the core's.
            raise ValueError("untrusted writers may not use the user or core source label")
        confidence = _confidence_for(author)
        created = self.clock()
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

    def _check_room(self) -> None:
        if self.count() >= MAX_MEMORY_ENTRIES:
            raise MemoryFull(f"memory is full ({MAX_MEMORY_ENTRIES} facts); forget some first")

    def _hold(self, text: str, source: str, author: str) -> Entry:
        key = _strict(text)
        pending = self.db.execute("SELECT * FROM memory WHERE status = ? ORDER BY id", (PENDING,)).fetchall()
        same = next((r for r in pending if _strict(r["text"]) == key), None)
        trusted = author in TRUSTED_AUTHORS
        if same is not None:
            # One question per fact. If you write it yourself, your version and your name take over the question.
            if trusted and same["author"] not in TRUSTED_AUTHORS:
                created = self.clock()
                confidence = _confidence_for(author)
                self.db.execute(
                    "UPDATE memory SET text = ?, norm = ?, source = ?, author = ?, created = ?, sources = ?,"
                    " confidence = ? WHERE id = ?",
                    (text, _norm(text), source, author, created, source_type(source), confidence, same["id"]),
                )
                self.db.commit()
                return Entry(same["id"], text, source, author, PENDING, created, confidence)
            return _entry_from_row(same)
        if not trusted:
            untrusted = [r for r in pending if r["author"] not in TRUSTED_AUTHORS]
            if len(untrusted) >= MAX_HELD_UNTRUSTED:
                raise ValueError("too many facts from outside are waiting for your answer; answer some first")
            site = _site_key(source)
            if sum(1 for r in untrusted if _site_key(r["source"]) == site) >= MAX_HELD_UNTRUSTED_PER_SITE:
                raise ValueError("this site already has too many facts waiting for your answer")
        created = self.clock()
        confidence = _confidence_for(author)
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, created, PENDING, source_type(source), confidence),
        )
        self.db.commit()
        return Entry(cur.lastrowid, text, source, author, PENDING, created, confidence)

    def pending(self) -> list[Entry]:
        """Held sensitive facts waiting for your yes or no. Never recalled."""
        rows = self.db.execute("SELECT * FROM memory WHERE status = ? ORDER BY id", (PENDING,)).fetchall()
        return [_entry_from_row(r) for r in rows]

    def consent(self, entry_id: int, approved: bool, answered_by: str = "user") -> bool:
        """Your answer on a held sensitive fact. Only True and False count.

        Only the owner can answer: answered_by must be "user", otherwise PermissionError. True moves the fact on like any new write. False removes every copy of it.
        """
        if type(approved) is not bool:
            raise TypeError("consent needs True (yes) or False (no)")
        if answered_by != "user":  # core code may never answer for the owner
            raise PermissionError("only the owner can answer a held fact")
        row = self.db.execute(
            "SELECT text, author FROM memory WHERE id = ? AND status = ?", (entry_id, PENDING)
        ).fetchone()
        if row is None:
            return False
        key = _strict(row["text"])
        if approved is False:
            # Every copy goes through discard(), which also drops its journal rows; then any history row
            # that still holds this wording goes too, so no text is left behind.
            for r in self.db.execute("SELECT id, text FROM memory").fetchall():
                if _strict(r["text"]) != key:
                    continue
                cur = self.db.execute("SELECT status FROM memory WHERE id = ?", (r["id"],)).fetchone()
                if cur is None:  # already gone with an earlier copy
                    continue
                if cur["status"] == "accepted":  # a copy in use is removed outright, not just discarded
                    self.forget(r["id"])
                else:
                    self.discard(r["id"])
            for h in self.db.execute("SELECT id, old_text FROM memory_history").fetchall():
                if _strict(h["old_text"]) == key:
                    self.db.execute("DELETE FROM memory_history WHERE id = ?", (h["id"],))
            self.db.commit()
            return True
        status = "accepted" if row["author"] in TRUSTED_AUTHORS else "candidate"
        self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (status, entry_id))
        linked = [h["memory_id"] for h in self.db.execute(
            "SELECT DISTINCT memory_id FROM memory_history WHERE action = 'correct-held' AND note = ?",
            (str(entry_id),),
        ).fetchall()]
        self.db.commit()
        for old_id in linked:  # a correction that was held waiting for this yes now supersedes its old wording
            if status == "accepted":
                self._supersede(old_id, entry_id)
        if status == "accepted":  # one wording in use: the other accepted wordings of this fact are retired
            for other in sorted(self._lineage(entry_id, LINK_KINDS) - {entry_id}):
                o = self.db.execute("SELECT * FROM memory WHERE id = ? AND status = 'accepted'", (other,)).fetchone()
                if o is not None:
                    self._journal(o, "contradict", "retired by your yes")
                    self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, other))
            self.db.commit()
        if status == "candidate":
            self._maybe_promote(row["text"])
        return True

    def _supersede(self, entry_id: int, new_id: int) -> None:
        """Mark an in-use wording and its in-use copies as replaced by new_id. Journaled, so undo works."""
        r = self.db.execute("SELECT * FROM memory WHERE id = ? AND status = 'accepted'", (entry_id,)).fetchone()
        if r is None:
            return
        key = _strict(r["text"])
        copies = [
            s for s in self.db.execute("SELECT * FROM memory WHERE status = 'accepted' AND id <> ?", (entry_id,))
            if _strict(s["text"]) == key
        ]
        self._journal(r, "correct", note=str(new_id))
        for c in copies:
            self._journal(c, "copy-of", note=str(new_id))
        for row_id in [entry_id] + [c["id"] for c in copies]:
            self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, row_id))
        self.db.commit()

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
        Held facts and sensitive facts are ignored: a sensitive fact is only stored on your yes.
        """
        if len(source) > MAX_SOURCE:
            raise ValueError(f"source is longer than {MAX_SOURCE} characters")
        if classify(source) == "credential":
            raise CredentialRefused("the source looks like a credential: Mahiki never stores those")
        if source.split(":", 1)[0].strip().lower() in TRUSTED_AUTHORS:
            raise ValueError("untrusted writers may not use the user or core source label")
        row = self.db.execute("SELECT text, status FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None or row["status"] == PENDING or classify(row["text"]) is not None:
            return
        self._check_room()
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " SELECT text, norm, ?, ?, ?, 'candidate', ?, ? FROM memory WHERE id = ?",
            (source, MERGED_AUTHOR, self.clock(), source_type(source), _confidence_for(MERGED_AUTHOR), entry_id),
        )
        self.db.commit()
        self._maybe_promote(row["text"])

    def accept(self, entry_id: int) -> None:
        """Your explicit OK on a candidate. Held sensitive facts need consent(), not accept()."""
        self.db.execute(
            "UPDATE memory SET status = 'accepted' WHERE id = ? AND status = 'candidate'", (entry_id,)
        )
        self.db.commit()

    def forget(self, entry_id: int) -> bool:
        """Delete means delete: the row is gone from search and from storage (secure_delete overwrites it).

        Earlier and later wordings of the same fact go too, and so does their history."""
        if self.db.execute("SELECT 1 FROM memory WHERE id = ?", (entry_id,)).fetchone() is None:
            return False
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
            (r["id"], self.clock(), action, note, r["text"], r["norm"], r["source"], r["author"],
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
        if new.status == PENDING:
            # Held for your yes: keep the link, so a yes later supersedes the old wording, and a no removes it.
            self._journal(r, "correct-held", note=str(new.id))
            self.db.commit()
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
            self._retire_others(new.id)
        self.db.commit()
        return new

    def _retire_others(self, entry_id: int) -> None:
        """Only one wording of a fact may be in use: mark every other one, journaled. The caller commits."""
        for other in sorted(self._lineage(entry_id, LINK_KINDS) - {entry_id}):
            o = self.db.execute("SELECT * FROM memory WHERE id = ? AND status = 'accepted'", (other,)).fetchone()
            if o is not None:
                self._journal(o, "contradict", "retired")
                self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, other))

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
        # Join the wordings on both sides of this one, so the rest still count as one fact.
        before = [h["memory_id"] for h in self.db.execute(
            "SELECT DISTINCT memory_id FROM memory_history"
            " WHERE action IN ('correct', 'copy-of', 'correct-held') AND note = ?", (str(entry_id),)).fetchall()]
        after = [h["note"] for h in self.db.execute(
            "SELECT DISTINCT note FROM memory_history"
            " WHERE action IN ('correct', 'copy-of', 'correct-held') AND memory_id = ?", (entry_id,)).fetchall()]
        for old_id in before:
            for new_id in after:
                self._journal(self._row(old_id), "correct-held", note=new_id)
        if not (before and after):
            # The first (or last) wording goes, so nothing above ties its neighbours together: link them directly.
            # The link is stored as already undone, so it never uses up one of your undo steps.
            near = [r["id"] for r in self.db.execute("SELECT id FROM memory ORDER BY id")
                    if str(r["id"]) in {str(n) for n in before + after}]
            for a, b in zip(near, near[1:]):
                self._journal(self._row(a), "correct-held", note=str(b))
                self.db.execute("UPDATE memory_history SET undone_at = ? WHERE id = last_insert_rowid()", (self.clock(),))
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
        # Undoing one saved copy must not reach its replacement; other undos see every link, held ones too.
        kinds = ("correct",) if j["action"] == "copy-of" else ("correct", "correct-held")
        lineage = self._lineage(entry_id, kinds)
        self.db.execute(
            "UPDATE memory SET text = ?, norm = ?, source = ?, author = ?, status = ?, confidence = ?,"
            " sources = ? WHERE id = ?",
            (j["old_text"], j["old_norm"], j["old_source"], j["old_author"], j["old_status"],
             j["old_confidence"], j["old_sources"], entry_id),
        )
        restored = j["old_status"] == "accepted"
        if j["action"] == "copy-of" and restored:
            # A saved copy stays superseded while any other wording of the fact is in use, not only its direct
            # replacement: that one may itself have been replaced since. Undo never brings back two wordings.
            key = _strict(j["old_text"])
            for other in self._lineage(entry_id, LINK_KINDS) - {entry_id}:
                o = self.db.execute("SELECT text, status FROM memory WHERE id = ?", (other,)).fetchone()
                if o is not None and o["status"] == "accepted" and _strict(o["text"]) != key:
                    self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, entry_id))
                    restored = False
                    break
        self.db.execute("UPDATE memory_history SET undone_at = ? WHERE id = ?", (self.clock(), j["id"]))
        if j["action"] == "correct" and j["note"].isdigit():
            rep_row = self.db.execute("SELECT * FROM memory WHERE id = ?", (int(j["note"]),)).fetchone()
            if rep_row is not None and rep_row["status"] != STATUS_CONTRADICTED:
                self._journal(rep_row, "contradict", "undo")  # cancels the replacement, held or in use
                self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (STATUS_CONTRADICTED, rep_row["id"]))
        if restored:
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
        return _entry_from_row(r) if r is not None else None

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
        # Highest confidence first among equal matches, so a copy you saved yourself wins over an older web copy.
        scored.sort(key=lambda x: (-x[0], -self._entry(x[2]).confidence, x[1]))
        out, seen, now = [], set(), self.clock()
        for _, _, r in scored:
            key = _strict(r["text"])
            if key in seen:
                continue
            seen.add(key)
            out.append(replace(_entry_from_row(r), stale=now - r["created"] > STALE_AFTER_S))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [_entry_from_row(r) for r in rows]

    def accepted_all(self) -> list[Entry]:
        self._reconcile()
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'accepted' ORDER BY id").fetchall()
        return [_entry_from_row(r) for r in rows]

    def exists(self, entry_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM memory WHERE id = ?", (entry_id,)).fetchone() is not None

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
