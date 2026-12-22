"""Named users. A user has a name (shown to people) and a key (the lock).

- The name alone never identifies a user. Login needs the name AND the key.
- Keys are random. Only a SHA-256 hash of each key is stored.
- Sessions end after 30 minutes idle, or 12 hours after login, whichever comes first.
  Logout and a key reset end them at once.
- Five wrong logins within 10 minutes lock that name for 15 minutes. Twenty wrong logins from one
  source address within 10 minutes lock that address for 15 minutes, across all names.
- A lock only refuses wrong keys. A correct key always logs in, so nobody can lock the owner out
  by guessing. The lock still stops anyone from guessing quickly.
- The lock applies to any name, so it does not reveal whether a name exists. Wrong name and wrong
  key get the same answer.
- Tokens live in server memory. A restart ends every session.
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
from typing import Any

from .dbcheck import refuse_planted

NAME_RE = re.compile(r"[^\W_][\w .'\-]{0,39}")
TOKEN_TTL_S = 12 * 3600  # absolute: a session never lasts longer than this
IDLE_TTL_S = 30 * 60  # a session ends after this long without a request
MAX_FAILS = 5
FAIL_WINDOW_S = 10 * 60
LOCK_S = 15 * 60
MAX_SESSIONS_PER_USER = 20  # live sessions one user can hold; a new login ends the oldest of their own
MAX_TRACKED = 10_000  # login-failure records and live tokens kept in memory, at most
APPROVAL_MAX_FAILS = 5  # wrong approval keys for one user before approvals lock
APPROVAL_LOCK_S = 15 * 60  # the approval lock; logins are not affected
MAX_SRC_FAILS = 20  # wrong logins from one source address, across all names, in one window
SWEEP_AT = 1_000  # above this many records, stale ones are dropped when a new one is added


class UserError(ValueError):
    """A name or request that is not allowed."""


class NameTaken(UserError):
    pass


class NoSuchUser(UserError):
    pass


class LoginFailed(PermissionError):
    pass


class Disabled(PermissionError):
    """The right key, but an admin disabled this account. Only said after the key is checked."""


class LockedOut(PermissionError):
    """Too many wrong logins for this name. Try again after the lock time."""


@dataclass(frozen=True)
class User:
    id: str
    name: str


def normalize_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise UserError("name must be text")
    # NFKC folds full-width forms (Ａlice -> Alice). Letters must be Latin, so a Cyrillic or Greek
    # look-alike of a Latin name cannot be made. Accents are allowed.
    name = " ".join(unicodedata.normalize("NFKC", raw).split())
    if not NAME_RE.fullmatch(name) or any(
            ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN") for ch in name):
        raise UserError("name must be 1 to 40 Latin letters, digits, spaces, . ' - or _, starting with a letter or digit")
    return name


def name_key(name: str) -> str:
    """The lookup key for a name: no case, no accents. 'Álice' and 'alice' are the same name."""
    decomposed = unicodedata.normalize("NFD", name)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").casefold()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Users:
    """User accounts, sessions and login limits. Callers serialize access (the Service holds one lock)."""

    def __init__(self, path: str | Path, clock=time.time) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        refuse_planted(self.db, Path(path).name)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE,
                key_hash TEXT NOT NULL,
                created REAL NOT NULL,
                session_gen INTEGER NOT NULL DEFAULT 0,
                disabled INTEGER NOT NULL DEFAULT 0,
                deleting INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        self._migrate()
        self.clock = clock
        # hash(token) -> (user id, session generation, absolute end, idle end)
        self._tokens: dict[str, tuple[str, int, float, float]] = {}
        self._fails: dict[str, list[float]] = {}  # name key -> [wrong count, window start, locked until]
        self._src_fails: dict[str, list[float]] = {}  # source address -> same record shape
        self._appr_fails: dict[str, list[float]] = {}  # wrong approval keys per user: approvals only

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        """Bring a database made by an older version up to the current schema. Existing rows are kept."""
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(users)")}
        if "session_gen" not in columns:
            self.db.execute("ALTER TABLE users ADD COLUMN session_gen INTEGER NOT NULL DEFAULT 0")
            self.db.commit()
        if "disabled" not in columns:
            self.db.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
            self.db.commit()
        if "deleting" not in columns:
            self.db.execute("ALTER TABLE users ADD COLUMN deleting INTEGER NOT NULL DEFAULT 0")
            self.db.commit()

    # --- accounts -----------------------------------------------------------

    def create(self, raw_name: object) -> tuple[User, str]:
        name = normalize_name(raw_name)
        key = "k_" + secrets.token_urlsafe(24)
        user_id = secrets.token_hex(16)
        try:
            self.db.execute(
                "INSERT INTO users (id, name, name_key, key_hash, created) VALUES (?, ?, ?, ?, ?)",
                (user_id, name, name_key(name), _hash(key), self.clock()),
            )
        except sqlite3.IntegrityError:
            raise NameTaken("that name is taken") from None
        self.db.commit()
        return User(user_id, name), key

    def reset_key(self, raw_name: object) -> tuple[User, str]:
        """New key for an existing user. Every session of that user ends now."""
        name = normalize_name(raw_name)
        row = self.db.execute("SELECT id, name FROM users WHERE name_key = ?", (name_key(name),)).fetchone()
        if row is None:
            raise NoSuchUser("no such user")
        key = "k_" + secrets.token_urlsafe(24)
        # The generation lives in the database, so a reset from another process ends sessions here too.
        self.db.execute(
            "UPDATE users SET key_hash = ?, session_gen = session_gen + 1 WHERE id = ?", (_hash(key), row["id"])
        )
        self.db.commit()
        self.revoke_user(row["id"])
        self._fails.pop(name_key(name), None)
        return User(row["id"], row["name"]), key

    def find_by_name(self, raw_name: object) -> User | None:
        try:
            name = normalize_name(raw_name)
        except UserError:
            return None
        row = self.db.execute("SELECT id, name FROM users WHERE name_key = ?", (name_key(name),)).fetchone()
        return User(row["id"], row["name"]) if row else None

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def find(self, raw_name: object) -> User | None:
        """The user with this name (case-insensitive), or None. For admin tools only."""
        name = normalize_name(raw_name)
        row = self.db.execute("SELECT id, name FROM users WHERE name_key = ?", (name_key(name),)).fetchone()
        return User(row["id"], row["name"]) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT id, name, disabled, deleting, created FROM users ORDER BY name_key").fetchall()
        return [{"id": r["id"], "name": r["name"], "disabled": bool(r["disabled"]),
                 "deleting": bool(r["deleting"]), "created": r["created"]} for r in rows]

    def mark_deleting(self, user_id: str) -> None:
        """First step of a delete: the account is disabled and its sessions end. The row stays until
        the data folder is gone, so a delete that fails part way can be finished by name."""
        self.db.execute(
            "UPDATE users SET disabled = 1, deleting = 1, session_gen = session_gen + 1 WHERE id = ?",
            (user_id,),
        )
        self.db.commit()
        self.revoke_user(user_id)

    def is_deleting(self, user_id: str) -> bool:
        row = self.db.execute("SELECT deleting FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(row and row["deleting"])

    def set_disabled(self, user_id: str, disabled: bool) -> None:
        """A disabled user cannot log in, and every session they hold ends now. Data is kept."""
        self.db.execute(
            "UPDATE users SET disabled = ?, session_gen = session_gen + 1 WHERE id = ?",
            (1 if disabled else 0, user_id),
        )
        self.db.commit()
        self.revoke_user(user_id)

    def delete_row(self, user_id: str, name: str) -> None:
        """Remove the account so it can never log in again. The data folder is removed by the caller."""
        self.db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.db.commit()
        self.revoke_user(user_id)
        self._fails.pop(name_key(name), None)

    def all(self) -> list[User]:
        """Every user, for the owner's doctor command. Names only; no keys."""
        return [User(id=r[0], name=r[1]) for r in
                self.db.execute("SELECT id, name FROM users ORDER BY name_key").fetchall()]

    def get(self, user_id: str) -> User | None:
        row = self.db.execute("SELECT id, name FROM users WHERE id = ?", (user_id,)).fetchone()
        return User(row["id"], row["name"]) if row else None

    def _check_lock(self, key: str, source: str = "local") -> None:
        now = self.clock()
        if _locked(self._fails, key, now) or _locked(self._src_fails, "src:" + source, now):
            raise LockedOut("too many attempts")

    def _record_fail(self, key: str, source: str = "local") -> None:
        self._bump(self._fails, key, MAX_FAILS)
        self._bump(self._src_fails, "src:" + source, MAX_SRC_FAILS)

    def _bump(self, table: dict[str, list[float]], key: str, max_fails: int) -> None:
        now = self.clock()
        rec = table.get(key)
        if rec is None:
            if len(table) >= SWEEP_AT:
                self._sweep(table, now)
            if len(table) >= MAX_TRACKED:
                self._evict_unlocked(now, table)
            if len(table) >= MAX_TRACKED:
                # Every slot is a locked entry. Locked records are never evicted, so a flood cannot
                # clear a lock. New names are refused for now instead (fail closed).
                raise LockedOut("too many attempts right now; wait and try again")
            rec = [0, now, 0.0]
        elif now - rec[1] > FAIL_WINDOW_S:
            rec = [0, now, 0.0]
        rec[0] += 1
        if rec[0] >= max_fails:
            rec = [0, now, now + LOCK_S]
        table[key] = rec

    def check_key(self, user_id: str, key: object, source: str = "local") -> bool:
        """Re-check a user's key for a step-up (approving a tier-3 action). No session is made.
        Its wrong keys have their own lock (APPROVAL_MAX_FAILS, then APPROVAL_LOCK_S): approvals only.
        Logins are not affected, so the owner can always log in."""
        row = self.db.execute("SELECT name_key, key_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None or not isinstance(key, str):
            return False
        lock_key = row["name_key"]
        if _locked(self._appr_fails, lock_key, self.clock()):
            raise LockedOut("approvals are locked")
        if hmac.compare_digest(row["key_hash"], _hash(key)):
            self._appr_fails.pop(lock_key, None)
            return True
        self._bump(self._appr_fails, lock_key, APPROVAL_MAX_FAILS)
        return False

    def approval_lock_key(self, user_id: str) -> str | None:
        """Identifies one approval lock (its end time), so an alert for it is sent once. None if not locked."""
        row = self.db.execute("SELECT name_key FROM users WHERE id = ?", (user_id,)).fetchone()
        rec = self._appr_fails.get(row["name_key"]) if row is not None else None
        if rec is None or rec[2] <= self.clock():
            return None
        return str(int(rec[2]))

    def approvals_locked(self, user_id: str) -> bool:
        row = self.db.execute("SELECT name_key FROM users WHERE id = ?", (user_id,)).fetchone()
        return row is not None and _locked(self._appr_fails, row["name_key"], self.clock())

    def confirm_key(self, user: User, key: object, source: str = "local") -> None:
        """Step-up: prove the user's key again without starting a session. Wrong keys count as logins."""
        row = self.db.execute("SELECT key_hash FROM users WHERE id = ?", (user.id,)).fetchone()
        given = _hash(key if isinstance(key, str) else "")
        if row is not None and isinstance(key, str) and hmac.compare_digest(row["key_hash"], given):
            return
        lock_key = name_key(user.name)
        self._check_lock(lock_key, source)
        self._record_fail(lock_key, source)
        raise LoginFailed("wrong name or key")

    def login(self, raw_name: object, key: object, source: str = "local") -> tuple[str, User]:
        try:
            name = normalize_name(raw_name)
        except UserError:
            raise LoginFailed("wrong name or key") from None
        lock_key = name_key(name)
        row = self.db.execute(
            "SELECT id, name, key_hash, session_gen, disabled FROM users WHERE name_key = ?", (lock_key,)
        ).fetchone()
        given = _hash(key if isinstance(key, str) else "")
        stored = row["key_hash"] if row is not None else _hash("")  # same work either way
        if row is not None and isinstance(key, str) and hmac.compare_digest(stored, given):
            # A correct key always gets in, even while locked: a lock only refuses wrong keys.
            self._fails.pop(lock_key, None)
            if row["disabled"]:
                raise Disabled("this account is disabled")  # said only to someone who holds the right key
            user = User(row["id"], row["name"])
            return self._issue(user, row["session_gen"]), user
        self._check_lock(lock_key, source)
        self._record_fail(lock_key, source)
        raise LoginFailed("wrong name or key")

    def _sweep(self, table: dict[str, list[float]], now: float) -> None:
        """Drop records whose window has passed and that are not locked."""
        for key in [k for k, rec in table.items() if now - rec[1] > FAIL_WINDOW_S and rec[2] <= now]:
            del table[key]

    # --- sessions -----------------------------------------------------------

    def _issue(self, user: User, generation: int) -> str:
        token = "t_" + secrets.token_urlsafe(32)
        now = self.clock()
        if len(self._tokens) >= MAX_TRACKED:
            self._prune_tokens(now)
        # One user's logins only ever end that user's own oldest sessions. Nobody else's.
        mine = sorted((h for h, e in self._tokens.items() if e[0] == user.id), key=lambda h: self._tokens[h][3])
        for h in mine[: max(0, len(mine) - (MAX_SESSIONS_PER_USER - 1))]:
            del self._tokens[h]
        self._tokens[_hash(token)] = (user.id, generation, now + TOKEN_TTL_S, now + IDLE_TTL_S)
        return token

    def verify(self, token: str) -> User | None:
        """The user for a live session, or None. Each good call resets the idle timer.

        A session dies when its user's key is reset, even if the reset happened in another process,
        because the generation it was issued under no longer matches the database.
        """
        h = _hash(token)
        entry = self._tokens.get(h)
        if entry is None:
            return None
        user_id, generation, absolute_end, idle_end = entry
        now = self.clock()
        row = self.db.execute("SELECT session_gen, disabled FROM users WHERE id = ?", (user_id,)).fetchone()
        dead = row is None or row["disabled"] or row["session_gen"] != generation
        if now > absolute_end or now > idle_end or dead:
            del self._tokens[h]
            return None
        self._tokens[h] = (user_id, generation, absolute_end, now + IDLE_TTL_S)
        return self.get(user_id)

    def logout(self, token: str) -> None:
        self._tokens.pop(_hash(token), None)

    def revoke_user(self, user_id: str) -> None:
        for h in [h for h, entry in self._tokens.items() if entry[0] == user_id]:
            del self._tokens[h]

    def _prune_tokens(self, now: float) -> None:
        for h in [h for h, entry in self._tokens.items() if now > entry[2] or now > entry[3]]:
            del self._tokens[h]
        while len(self._tokens) >= MAX_TRACKED:  # still full: drop the sessions that will end soonest
            oldest = min(self._tokens, key=lambda h: self._tokens[h][3])
            del self._tokens[oldest]

    def _evict_unlocked(self, now: float, table: dict[str, list[float]] | None = None) -> None:
        """Drop the oldest records that are not locked. A locked record is never dropped."""
        table = self._fails if table is None else table
        for _, key in sorted((rec[1], key) for key, rec in table.items() if rec[2] <= now):
            if len(table) < MAX_TRACKED:
                break
            del table[key]


def _locked(table: dict[str, list[float]], key: str, now: float) -> bool:
    rec = table.get(key)
    return rec is not None and rec[2] > now
