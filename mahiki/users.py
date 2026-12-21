"""Named users. A user has a name (shown to people) and a key (the lock).

- The name alone never identifies a user. Login needs the name AND the key.
- Keys are random. Only a SHA-256 hash of each key is stored.
- Tokens are random, live in server memory, and expire after 12 hours.
- Wrong name and wrong key give the same answer, so names cannot be probed.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

NAME_RE = re.compile(r"[^\W_][\w .'\-]{0,39}")
TOKEN_TTL_S = 12 * 3600


class UserError(ValueError):
    """A name or request that is not allowed."""


class NameTaken(UserError):
    pass


class LoginFailed(PermissionError):
    pass


@dataclass(frozen=True)
class User:
    id: str
    name: str


def normalize_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise UserError("name must be text")
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    if not NAME_RE.fullmatch(name):
        raise UserError("name must be 1 to 40 letters, digits, spaces, . ' - or _, starting with a letter or digit")
    return name


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Users:
    """User accounts and tokens. Callers serialize access (the Service holds one lock)."""

    def __init__(self, path: str | Path, clock=time.time) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE,
                key_hash TEXT NOT NULL,
                created REAL NOT NULL
            );
            """
        )
        self.clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}  # hash(token) -> (user id, expires)

    def close(self) -> None:
        self.db.close()

    def create(self, raw_name: object) -> tuple[User, str]:
        name = normalize_name(raw_name)
        key = "k_" + secrets.token_urlsafe(24)
        user_id = secrets.token_hex(16)
        try:
            self.db.execute(
                "INSERT INTO users (id, name, name_key, key_hash, created) VALUES (?, ?, ?, ?, ?)",
                (user_id, name, name.casefold(), _hash(key), self.clock()),
            )
        except sqlite3.IntegrityError:
            raise NameTaken("that name is taken") from None
        self.db.commit()
        return User(user_id, name), key

    def login(self, raw_name: object, key: object) -> tuple[str, User]:
        try:
            name = normalize_name(raw_name)
        except UserError:
            raise LoginFailed("wrong name or key") from None
        row = self.db.execute(
            "SELECT id, name, key_hash FROM users WHERE name_key = ?", (name.casefold(),)
        ).fetchone()
        given = _hash(key if isinstance(key, str) else "")
        stored = row["key_hash"] if row is not None else _hash("")  # same work either way
        if row is None or not isinstance(key, str) or not hmac.compare_digest(stored, given):
            raise LoginFailed("wrong name or key")
        user = User(row["id"], row["name"])
        return self._issue(user), user

    def _issue(self, user: User) -> str:
        token = "t_" + secrets.token_urlsafe(32)
        self._tokens[_hash(token)] = (user.id, self.clock() + TOKEN_TTL_S)
        return token

    def verify(self, token: str) -> User | None:
        h = _hash(token)
        entry = self._tokens.get(h)
        if entry is None:
            return None
        user_id, expires = entry
        if self.clock() > expires:
            del self._tokens[h]
            return None
        return self.get(user_id)

    def get(self, user_id: str) -> User | None:
        row = self.db.execute("SELECT id, name FROM users WHERE id = ?", (user_id,)).fetchone()
        return User(row["id"], row["name"]) if row else None
