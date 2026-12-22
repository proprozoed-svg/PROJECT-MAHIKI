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
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit  # noqa: F401  (kept for readers of the site rules)

TRUSTED_AUTHORS = {"user", "core"}
MERGED_AUTHOR = "merged"  # rows added by merge_source are never trusted, whoever merged them
REPEATS_TO_ACCEPT = 2
SCHEMA_VERSION = 2
PENDING = "pending_consent"
MEMORY_TASK = "memory"  # task id passed to the approver, same shape as gateway approvals
MAX_TEXT = 1000  # memories are short facts; longer text is refused
MAX_SOURCE = 300
MAX_HELD_UNTRUSTED = 50  # held questions that web pages or specialists may queue, in all
MAX_HELD_UNTRUSTED_PER_SITE = 10
MAX_SHOWN = 300  # characters of fact text shown in a prompt or in 'why'
SAFE_FIELD = re.compile(r"[A-Za-z0-9._:/@-]{1,120}")

# Confidence is a plain 0-1 score chosen from who wrote the fact. These are design choices, not measurements.
CONFIDENCE_BY_AUTHOR = {"user": 1.0, "core": 0.9}
CONFIDENCE_UNTRUSTED = 0.4  # web pages, specialists, merged rows and anything else not trusted
CONFIDENCE_CONFIRMED = 0.8  # a candidate promoted because two source types agreed

# Approver(task_id, tool, args) -> True only on an explicit human yes (same contract as gateway.Approver)
Approver = Callable[[str, str, dict[str, Any]], bool]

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
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ο": "o", "α": "a", "ν": "v", "ρ": "p", "τ": "t", "ı": "i",
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X",
})
_FILLERS = {"\u3164", "\u115f", "\u1160", "\u2800"}  # Hangul and Braille fillers: invisible, used to split words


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
        else:
            state = "not used yet, waiting for your OK or a second source"
        return (
            f"#{self.id} {safe_text(self.text)}: {origin}. Saved {when}. "
            f"Confidence {self.confidence:.0%}. {state.capitalize()}."
        )


def safe_text(text: str, cap: int = MAX_SHOWN) -> str:
    """Show stored text as one quoted, escaped string, so it cannot start a new line or close a bracket."""
    body = json.dumps(text[:cap], ensure_ascii=False)[1:-1]  # escapes quotes, backslashes and newlines
    out = []
    for ch in body:
        if unicodedata.category(ch) in _ESCAPED_CATEGORIES:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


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
    """Promotion key: only canonical form, case and spacing are ignored.

    NFC, not NFKC, so '10²' and '102' stay different, and so do '-5' and '5'.
    """
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


SOURCE_TYPES = ("user", "core", "web", "specialist")


def source_type(source: str) -> str:
    """'web:site-a' -> 'web'. Two sites of one type are still one independent source.

    Only the fixed types count. Anything else (a bare address, 'http', a made-up prefix) is web,
    so it can never add a second independent source.
    """
    kind = source.split(":", 1)[0].strip().lower()
    return kind if kind in SOURCE_TYPES else "web"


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


class Memory:
    def __init__(self, path: str = ":memory:") -> None:
        if path == ":memory:":
            self.db = sqlite3.connect(path)
        else:
            old = os.umask(0o077)  # the file is created owner-only
            try:
                self.db = sqlite3.connect(path)
            finally:
                os.umask(old)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete = ON")  # deleted text is overwritten, not left in the file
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
                for r in self.db.execute("SELECT id, text FROM memory").fetchall():
                    self.db.execute("UPDATE memory SET norm = ? WHERE id = ?", (_norm(r["text"]), r["id"]))
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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

    def _hold(self, text: str, source: str, author: str) -> Entry:
        key = _strict(text)
        pending = self.db.execute("SELECT * FROM memory WHERE status = ? ORDER BY id", (PENDING,)).fetchall()
        same = next((r for r in pending if _strict(r["text"]) == key), None)
        trusted = author in TRUSTED_AUTHORS
        if same is not None:
            # One question per fact. If you write it yourself, your version and your name take over the question.
            if trusted and same["author"] not in TRUSTED_AUTHORS:
                created = time.time()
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
        created = time.time()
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

        Only the owner can answer: answered_by must be a trusted author (user or core), otherwise
        PermissionError. True moves the fact on like any new write. False removes every copy of it.
        """
        if type(approved) is not bool:
            raise TypeError("consent needs True (yes) or False (no)")
        if answered_by not in TRUSTED_AUTHORS:
            raise PermissionError("only the owner can answer a held fact")
        row = self.db.execute(
            "SELECT text, author FROM memory WHERE id = ? AND status = ?", (entry_id, PENDING)
        ).fetchone()
        if row is None:
            return False
        key = _strict(row["text"])
        if approved is False:
            for r in self.db.execute("SELECT id, text FROM memory").fetchall():
                if _strict(r["text"]) == key:
                    self.db.execute("DELETE FROM memory WHERE id = ?", (r["id"],))
            self.db.commit()
            return True
        status = "accepted" if row["author"] in TRUSTED_AUTHORS else "candidate"
        self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (status, entry_id))
        self.db.commit()
        if status == "candidate":
            self._maybe_promote(row["text"])
        return True

    def _maybe_promote(self, text: str) -> None:
        key = _strict(text)
        if not any(ch.isalnum() for ch in key):
            return  # nothing to compare, so never promote on it
        rows = self.db.execute("SELECT id, text, source FROM memory WHERE status = 'candidate'").fetchall()
        matching = [r for r in rows if _strict(r["text"]) == key]
        types = {source_type(r["source"]) for r in matching}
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
        row = self.db.execute("SELECT text, status FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None or row["status"] == PENDING or classify(row["text"]) is not None:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)"
            " SELECT text, norm, ?, ?, ?, 'candidate', ?, ? FROM memory WHERE id = ?",
            (source, MERGED_AUTHOR, time.time(), source_type(source), _confidence_for(MERGED_AUTHOR), entry_id),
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
        """Delete means delete: the row is gone from search and from storage (secure_delete overwrites it)."""
        cur = self.db.execute("DELETE FROM memory WHERE id = ?", (entry_id,))
        self.db.commit()
        return cur.rowcount == 1

    def provenance(self, entry_id: int) -> Entry | None:
        """Where one entry came from, whatever its status. None when it does not exist."""
        r = self.db.execute("SELECT * FROM memory WHERE id = ?", (entry_id,)).fetchone()
        return _entry_from_row(r) if r is not None else None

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
        scored.sort(key=lambda x: (-x[0], x[1]))
        out, seen = [], set()
        for _, _, r in scored:
            key = _strict(r["text"])
            if key in seen:
                continue
            seen.add(key)
            out.append(_entry_from_row(r))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [_entry_from_row(r) for r in rows]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
