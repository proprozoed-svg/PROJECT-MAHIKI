"""Per-user conversation history, in the user's own SQLite file.

- Plaintext on disk. Encryption at rest is not built yet (see README, NOT_BUILT).
- Capped: MAX_CONVERSATIONS per user, MAX_TURNS per conversation, MAX_TEXT characters per turn.
- Redacted before it is stored: key-shaped tokens, and "password is X" style pairs, are replaced.
- Delete removes the rows, and secure_delete overwrites the freed pages, so the text is gone from the file.
- No summaries are stored. The service rebuilds the compacted view from stored turns on every
  request, so a deleted conversation leaves no summary behind.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .dbcheck import refuse_planted

MAX_CONVERSATIONS = 100
MAX_TURNS = 200
MAX_TEXT = 4000
TITLE_CHARS = 60
LOAD_TURNS = 40

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    conv TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_by_conv ON turns (conv, seq);
"""

SECRET_TOKEN = re.compile(r"\b(?:k|t)_[A-Za-z0-9_\-]{16,}|\bsk-[A-Za-z0-9_\-]{12,}")
# A secret word, optionally with up to two words before it ("gate code", "wifi password", "api key"),
# then "is", "=" or ":", then the value.
SECRET_PAIR = re.compile(
    r"(?i)\b((?:[a-z0-9_-]+\s+){0,2}(?:password|passwd|passcode|passphrase|pin|secret|code|otp|cvv|token|key))"
    r"\s*(?:is|=|:)\s*\S+"
)


class HistoryError(ValueError):
    pass


class ConversationLimit(HistoryError):
    pass


# Credentials with a fixed shape, whatever the words around them: GitHub, AWS, JWT, PEM private keys.
SECRET_SHAPES = re.compile(
    r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
# A name that ends in token, key, password or secret, then = or :, as in access_token=, apikey=, "password":
SECRET_KEYED = re.compile(
    r"(?i)(\b(?:[\w-]*(?:token|apikey|api_key|password|passwd|secret|passphrase|private_key|pwd)[\w-]*|pass)[\"']?)"
    r"\s*[=:]\s*[\"']?[^\s\"'&,}]+"
)
# Whole PEM blocks, including the body. A block cut off before its END line is cut to the end of the text.
SECRET_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")
# Bearer and Basic credentials, and the provider key shapes that have fixed prefixes.
SECRET_PREFIXED = re.compile(
    r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|\bxox[abposr]-[A-Za-z0-9-]{10,}"
    r"|\b[sr]k_(?:live|test)_[A-Za-z0-9]{8,}"
    r"|\bAIza[0-9A-Za-z_-]{20,}"
)
# "password hunter2": a password word followed directly by a value. Ordinary phrases are not touched.
SECRET_BARE = re.compile(
    r"(?i)\b(password|passwd|passcode|passphrase)\s+(?!(?:is|was|are|field|prompt|policy|rules?|hint|reset|"
    r"change|changed|manager|for|to|and|or|the|a|an|of|on|in|with|please|still|here|now|again|expired)\b)\S+"
)
_B64_RUN = re.compile(r"[A-Za-z0-9+/=_-]{20,}")


def _b64_hides_secret(run: str) -> bool:
    """A base64 run that decodes to something the other rules would catch. Checked, not assumed."""
    import base64
    padded = run + "=" * (-len(run) % 4)
    try:
        raw = base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except ValueError:
        return False
    inner = raw.decode("utf-8", errors="ignore")
    return bool(SECRET_TOKEN.search(inner) or SECRET_SHAPES.search(inner) or SECRET_PREFIXED.search(inner)
                or SECRET_KEYED.search(inner) or SECRET_PEM.search(inner))


def _redact_once(text: str) -> str:
    text = SECRET_PEM.sub("[redacted]", text)
    text = SECRET_TOKEN.sub("[redacted]", text)
    text = SECRET_SHAPES.sub("[redacted]", text)
    text = SECRET_PREFIXED.sub("[redacted]", text)
    text = _B64_RUN.sub(lambda m: "[redacted]" if _b64_hides_secret(m.group(0)) else m.group(0), text)
    text = SECRET_KEYED.sub(lambda m: f"{m.group(1)} [redacted]", text)  # keeps the name, drops the value
    text = SECRET_BARE.sub(lambda m: f"{m.group(1)} [redacted]", text)
    return SECRET_PAIR.sub(lambda m: f"{m.group(1)} [redacted]", text)  # keeps the label, drops the value


def redact(text: str) -> str:
    """Remove secrets. Runs on the text as written, then again on its percent-decoded form, so an
    encoded value (token%3D...) is caught too."""
    from urllib.parse import unquote
    text = _redact_once(text)
    decoded = unquote(text)
    return _redact_once(decoded) if decoded != text else text


def _cap(text: str) -> str:
    return redact(text)[:MAX_TEXT]


@dataclass(frozen=True)
class Turn:
    role: str
    text: str
    created: float


class History:
    def __init__(self, path: str | Path, clock=time.time) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        refuse_planted(self.db, Path(path).name)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA secure_delete = ON")  # freed pages are overwritten, not left behind
        self.db.executescript(SCHEMA)
        self.clock = clock

    def close(self) -> None:
        self.db.close()

    def create(self) -> str:
        count = self.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        if count >= MAX_CONVERSATIONS:
            raise ConversationLimit(f"conversation limit is {MAX_CONVERSATIONS}; delete one first")
        cid = secrets.token_hex(16)
        now = self.clock()
        self.db.execute("INSERT INTO conversations (id, title, created, updated) VALUES (?, '', ?, ?)", (cid, now, now))
        self.db.commit()
        return cid

    def exists(self, cid: str) -> bool:
        return self.db.execute("SELECT 1 FROM conversations WHERE id = ?", (cid,)).fetchone() is not None

    def list(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT c.id, c.title, c.updated, COUNT(t.seq) AS turns FROM conversations c"
            " LEFT JOIN turns t ON t.conv = c.id GROUP BY c.id ORDER BY c.updated DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def get(self, cid: str) -> dict | None:
        meta = self.db.execute("SELECT id, title, created, updated FROM conversations WHERE id = ?", (cid,)).fetchone()
        if meta is None:
            return None
        rows = self.db.execute(
            "SELECT role, text, created FROM turns WHERE conv = ? ORDER BY seq", (cid,)
        ).fetchall()
        return {**dict(meta), "turns": [dict(r) for r in rows]}

    def recent(self, cid: str, limit: int = LOAD_TURNS) -> list[Turn]:
        rows = self.db.execute(
            "SELECT role, text, created FROM turns WHERE conv = ? ORDER BY seq DESC LIMIT ?", (cid, limit)
        ).fetchall()
        return [Turn(r["role"], r["text"], r["created"]) for r in reversed(rows)]

    def append(self, cid: str, user_text: str, assistant_text: str) -> None:
        now = self.clock()
        user_clean, reply_clean = _cap(user_text), _cap(assistant_text)
        self.db.execute("INSERT INTO turns (conv, role, text, created) VALUES (?, 'user', ?, ?)", (cid, user_clean, now))
        self.db.execute("INSERT INTO turns (conv, role, text, created) VALUES (?, 'assistant', ?, ?)", (cid, reply_clean, now))
        self.db.execute(
            "UPDATE conversations SET title = CASE WHEN title = '' THEN ? ELSE title END, updated = ? WHERE id = ?",
            (user_clean[:TITLE_CHARS], now, cid),
        )
        extra = self.db.execute("SELECT COUNT(*) FROM turns WHERE conv = ?", (cid,)).fetchone()[0] - MAX_TURNS
        if extra > 0:  # oldest turns go first
            self.db.execute(
                "DELETE FROM turns WHERE seq IN (SELECT seq FROM turns WHERE conv = ? ORDER BY seq LIMIT ?)",
                (cid, extra),
            )
        self.db.commit()

    def delete(self, cid: str) -> bool:
        self.db.execute("DELETE FROM turns WHERE conv = ?", (cid,))
        cur = self.db.execute("DELETE FROM conversations WHERE id = ?", (cid,))
        self.db.commit()
        return cur.rowcount == 1
