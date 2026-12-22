"""Device allow-list. The server takes requests only from registered devices.

- Each device has its own key (dk_...), shown once when added, stored as a SHA-256 digest, and
  bound to one user. A request without a live device key is refused, even with a valid user key.
- At most `limit` devices are active at once (default 3, MAHIKI_MAX_DEVICES or serve --max-devices).
  A device is active while it has a request in flight, or a session that made a request in the
  last IDLE_TTL_S seconds. An idle device frees its slot. A device past the limit gets 429 and
  the names of the active devices.
- Revoking a device refuses its key at once, ends the sessions that were started from it, and
  lets a request already in flight finish.

DeviceStore lives in the users database and is used under the service's accounts lock.
DeviceSlots is in memory: it is the live state, and it resets when the server restarts.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable

from .users import IDLE_TTL_S, NAME_RE, UserError

DEFAULT_MAX_DEVICES = 3
MAX_DEVICES_CEILING = 20
DEVICE_KEY_PREFIX = "dk_"
SAVE_EVERY_S = 60  # last-seen is written to the database at most this often per device
MIN_REF = 6  # a device can be revoked by its id, or by an id prefix this long or longer


class DeviceError(ValueError):
    pass


class DeviceLimit(Exception):
    def __init__(self, active: list[str]) -> None:
        super().__init__("device limit reached")
        self.active = active


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def valid_device_name(raw: object) -> str:
    if not isinstance(raw, str) or not NAME_RE.fullmatch(raw.strip()):
        raise UserError("a device name is letters, digits, spaces and . ' - (up to 40 characters)")
    return raw.strip()


_USABLE = "revoked = 0 AND user_id IN (SELECT id FROM users WHERE disabled = 0 AND deleting = 0)"


class DeviceStore:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                created REAL NOT NULL,
                last_seen REAL NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0
            );
            """
        )

    def add(self, user_id: str, name: str, now: float) -> tuple[str, str]:
        device_id = secrets.token_hex(16)
        key = DEVICE_KEY_PREFIX + secrets.token_urlsafe(32)
        self.db.execute(
            "INSERT INTO devices (id, user_id, name, key_hash, created, last_seen) VALUES (?, ?, ?, ?, ?, 0)",
            (device_id, user_id, name, _hash(key), now),
        )
        self.db.commit()
        return device_id, key

    def for_key(self, key: object) -> dict[str, Any] | None:
        """The device with this key, or None when it was revoked or its account is disabled or deleted."""
        if not isinstance(key, str) or not key.startswith(DEVICE_KEY_PREFIX):
            return None
        digest = _hash(key)
        row = self.db.execute("SELECT * FROM devices WHERE key_hash = ? AND revoked = 0 AND user_id IN "
                              "(SELECT id FROM users WHERE disabled = 0 AND deleting = 0)", (digest,)).fetchone()
        if row is None or not hmac.compare_digest(row["key_hash"], digest):
            return None
        return dict(row)

    def list(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT d.id, d.name, d.user_id, d.created, d.last_seen, d.revoked, u.name AS user_name "
            "FROM devices d LEFT JOIN users u ON u.id = d.user_id ORDER BY d.created"
        ).fetchall()
        return [dict(r) for r in rows]

    def find(self, ref: object) -> dict[str, Any]:
        if not isinstance(ref, str) or len(ref) < MIN_REF:
            raise DeviceError(f"give the device id, or at least the first {MIN_REF} characters of it")
        rows = self.db.execute("SELECT * FROM devices WHERE id LIKE ? AND revoked = 0", (ref.lower() + "%",)).fetchall()
        if not rows:
            raise DeviceError("no live device with that id")
        if len(rows) > 1:
            raise DeviceError("that id matches more than one device; give more characters")
        return dict(rows[0])

    def usable_ids(self) -> set[str]:
        """Devices that may hold a slot: not revoked, and their account exists and is on."""
        return {r["id"] for r in self.db.execute(f"SELECT id FROM devices WHERE {_USABLE}")}

    def forget_user(self, user_id: str) -> None:
        self.db.execute("DELETE FROM devices WHERE user_id = ?", (user_id,))
        self.db.commit()

    def revoke(self, device_id: str) -> None:
        self.db.execute("UPDATE devices SET revoked = 1 WHERE id = ?", (device_id,))
        self.db.commit()

    def recently_seen(self, since: float) -> list[dict[str, Any]]:
        """Live devices with a request at or after `since`. Used at startup to rebuild the slots."""
        rows = self.db.execute(
            "SELECT id, name, last_seen FROM devices WHERE " + _USABLE + " AND last_seen >= ? AND last_seen > 0",
            (since,)).fetchall()
        return [dict(r) for r in rows]

    def touch(self, device_id: str, now: float) -> None:
        self.db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now, device_id))
        self.db.commit()


class DeviceSlots:
    """Live device state: which devices are active now, and how many requests each has in flight."""

    def __init__(self, limit: int = DEFAULT_MAX_DEVICES, clock: Callable[[], float] = time.monotonic,
                 idle_s: float = IDLE_TTL_S) -> None:
        self.limit = limit
        self.clock = clock
        self.idle_s = idle_s
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}  # device id -> last request time (a live session)
        self._inflight: dict[str, int] = {}  # device id -> requests in progress
        self._names: dict[str, str] = {}

    def _prune(self, now: float) -> None:
        for device_id in list(self._last):
            if self._inflight.get(device_id, 0) == 0 and now - self._last[device_id] > self.idle_s:
                del self._last[device_id]
                self._names.pop(device_id, None)

    def _active(self, now: float) -> list[str]:
        self._prune(now)
        busy = [d for d, n in self._inflight.items() if n > 0]
        return sorted(set(self._last) | set(busy))

    def admit(self, device_id: str, name: str) -> None:
        """Let one request in, or raise DeviceLimit when the device is new and the limit is full."""
        with self._lock:
            now = self.clock()
            active = self._active(now)
            if device_id not in active and len(active) >= self.limit:
                raise DeviceLimit([self._names.get(d, "a device") for d in active])
            self._last[device_id] = now
            self._names[device_id] = name
            self._inflight[device_id] = self._inflight.get(device_id, 0) + 1

    def release(self, device_id: str) -> None:
        with self._lock:
            left = self._inflight.get(device_id, 0) - 1
            if left > 0:
                self._inflight[device_id] = left
                return
            self._inflight.pop(device_id, None)
            if device_id not in self._last:
                self._names.pop(device_id, None)

    def end(self, device_id: str) -> None:
        """The device's session ended (logout or revoke). A request still in flight keeps the slot until it finishes."""
        with self._lock:
            self._last.pop(device_id, None)
            if self._inflight.get(device_id, 0) == 0:
                self._names.pop(device_id, None)

    def holders(self) -> set[str]:
        with self._lock:
            return set(self._last)

    def restore(self, rows: list[dict[str, Any]]) -> None:
        """Put back the sessions saved in the database, so a restart does not free the slots early."""
        with self._lock:
            for row in rows:
                self._last[row["id"]] = float(row["last_seen"])
                self._names[row["id"]] = row["name"]

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self.clock()
            return [{"name": self._names.get(d, ""), "busy": self._inflight.get(d, 0) > 0}
                    for d in self._active(now)]
