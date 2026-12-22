"""Memory with a write gate and provenance.

Every entry records its text, source, author, time and confidence.
Only accepted entries are ever recalled. A fact from a web page or a specialist starts as a
candidate and needs either your explicit OK or the same fact from two different sources.
Recall can return nothing, and then Core must say it does not know.

Consent gate: a memory in a sensitive category (health, money) is held as "pending_consent" and is
never recalled until you say yes. A "no" deletes the held text. Credentials (passwords, PINs, OTPs,
API keys, tokens) are never stored at all, not even after a yes. Detection is keyword and pattern
based, so it can miss a sensitive fact that uses none of the words, and it can hold a harmless one.
"""
from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

TRUSTED_AUTHORS = {"user", "core"}
REPEATS_TO_ACCEPT = 2
WORD = re.compile(r"[a-z0-9]+")
PENDING = "pending_consent"
MEMORY_TASK = "memory"  # task id passed to the approver, same shape as gateway approvals

# approver(task_id, tool, args) -> True only on an explicit human yes (same contract as gateway.Approver)
Approver = Callable[[str, str, dict[str, Any]], bool]

_CREDENTIAL = [
    r"\bpass(word|wd|phrase|code)s?\b",
    r"\bpin\b",
    r"\botp\b",
    r"\bcvv\b",
    r"\bcvc\b",
    r"\bapi[ _-]?keys?\b",
    r"\bsecret\b",
    r"\btokens?\b",
    r"\bprivate key\b",
    r"\b2fa\b",
    r"\bone[- ]time (code|password)\b",
    r"\bsecurity (code|question|answer)\b",
    r"\b(sk|pk|ghp|gho|AKIA)[-_A-Za-z0-9]{12,}",          # key-shaped strings
    r"(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{20,}",  # long mixed random strings
]
_HEALTH = [
    r"\b(diagnos\w*|medicat\w*|medicines?|prescri\w*|tablets?|diabet\w*|asthma|allerg\w*|surger\w*|"
    r"hospital\w*|doctor|dr|pregnan\w*|cancer|depress\w*|anxiety|therap\w*|disease|illness|sick|"
    r"injur\w*|hiv|thyroid|migraine|insulin|dosage|blood (pressure|sugar|group|test)|mg)\b",
]
_MONEY = [
    r"\b(bank|accounts?|salary|income|loans?|debts?|owe[sd]?|emi|upi|ifsc|credit cards?|debit cards?|"
    r"savings|net worth|rent|invest\w*|rupees?|dollars?|inr|usd|rs)\b",
    r"[₹$€£]\s?\d",
    r"\d[\d,.]*\s?(rs|rupees|inr|usd|dollars|k|lakhs?|crores?)\b",
]
_CREDENTIAL_RE = [re.compile(p, re.IGNORECASE) for p in _CREDENTIAL]
_SENSITIVE_RE = {
    "health": [re.compile(p, re.IGNORECASE) for p in _HEALTH],
    "money": [re.compile(p, re.IGNORECASE) for p in _MONEY],
}


class CredentialRefused(ValueError):
    """Raised for any text that looks like a credential. It is never stored, even with consent."""


def classify(text: str) -> str | None:
    """Return "credential", "health", "money" or None. A credential match wins over the others."""
    if any(r.search(text) for r in _CREDENTIAL_RE):
        return "credential"
    for name, patterns in _SENSITIVE_RE.items():
        if any(r.search(text) for r in patterns):
            return name
    return None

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


@dataclass(frozen=True)
class Entry:
    id: int
    text: str
    source: str
    author: str
    status: str  # "accepted" or "candidate"


def _norm(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


class Memory:
    def __init__(self, path: str = ":memory:") -> None:
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def write(self, text: str, source: str, author: str, approver: Approver | None = None) -> Entry:
        """Write one fact. The gate decides whether it becomes accepted or stays a candidate.

        A sensitive fact (health, money) is held as pending_consent unless approver says True right now.
        A credential is refused and nothing is stored.
        """
        text = text.strip()
        if not text:
            raise ValueError("empty memory")
        category = classify(text)
        if category == "credential":
            raise CredentialRefused("looks like a credential: Mahiki never stores those")
        if category is not None:
            said_yes = approver is not None and approver(
                MEMORY_TASK, "memory.write", {"category": category, "source": source}
            ) is True
            if not said_yes:
                return self._hold(text, source, author)
        status = "accepted" if author in TRUSTED_AUTHORS else "candidate"
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, time.time(), status, source),
        )
        self.db.commit()
        entry = Entry(cur.lastrowid, text, source, author, status)
        if status == "candidate":
            self._maybe_promote(_norm(text))
        return entry

    def _hold(self, text: str, source: str, author: str) -> Entry:
        cur = self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (text, _norm(text), source, author, time.time(), PENDING, source),
        )
        self.db.commit()
        return Entry(cur.lastrowid, text, source, author, PENDING)

    def pending(self) -> list[Entry]:
        """Held sensitive facts waiting for your yes or no. Never recalled."""
        rows = self.db.execute("SELECT * FROM memory WHERE status = ? ORDER BY id", (PENDING,)).fetchall()
        return [Entry(r["id"], r["text"], r["source"], r["author"], PENDING) for r in rows]

    def consent(self, entry_id: int, approved: bool) -> bool:
        """Your answer on a held sensitive fact. A yes moves it on like any new write; a no deletes it."""
        row = self.db.execute(
            "SELECT norm, author FROM memory WHERE id = ? AND status = ?", (entry_id, PENDING)
        ).fetchone()
        if row is None:
            return False
        if not approved:
            self.db.execute("DELETE FROM memory WHERE id = ?", (entry_id,))
            self.db.commit()
            return True
        status = "accepted" if row["author"] in TRUSTED_AUTHORS else "candidate"
        self.db.execute("UPDATE memory SET status = ? WHERE id = ?", (status, entry_id))
        self.db.commit()
        if status == "candidate":
            self._maybe_promote(row["norm"])
        return True

    def _maybe_promote(self, norm: str) -> None:
        rows = self.db.execute(
            "SELECT id, sources FROM memory WHERE norm = ? AND status = 'candidate'", (norm,)
        ).fetchall()
        distinct = set()
        for r in rows:
            distinct.update(s for s in r["sources"].split("|") if s)
        if len(distinct) >= REPEATS_TO_ACCEPT:
            self.db.execute(
                "UPDATE memory SET status = 'accepted' WHERE norm = ? AND status = 'candidate'", (norm,)
            )
            self.db.commit()

    def merge_source(self, entry_id: int, source: str) -> None:
        """Record the same fact seen again from another source, then re-check promotion."""
        row = self.db.execute("SELECT norm, sources, status FROM memory WHERE id = ?", (entry_id,)).fetchone()
        if row is None or row["status"] == PENDING:
            return
        self.db.execute(
            "INSERT INTO memory (text, norm, source, author, created, status, sources)"
            " SELECT text, norm, ?, author, ?, 'candidate', ? FROM memory WHERE id = ?",
            (source, time.time(), source, entry_id),
        )
        self.db.commit()
        self._maybe_promote(row["norm"])

    def accept(self, entry_id: int) -> None:
        """Your explicit OK on a candidate. Held sensitive facts need consent(), not accept()."""
        self.db.execute(
            "UPDATE memory SET status = 'accepted' WHERE id = ? AND status = 'candidate'", (entry_id,)
        )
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
            out.append(Entry(r["id"], r["text"], r["source"], r["author"], r["status"]))
            if len(out) == limit:
                break
        return out

    def candidates(self) -> list[Entry]:
        rows = self.db.execute("SELECT * FROM memory WHERE status = 'candidate' ORDER BY id").fetchall()
        return [Entry(r["id"], r["text"], r["source"], r["author"], r["status"]) for r in rows]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0]
