"""Append-only journal: who, what, why, and which approval, one JSON line per event.

- Append only. This module has no way to edit or remove a line.
- Each line stores the SHA-256 of the line before it. verify() finds any edit, reorder, or
  deleted line. A person who rewrites the whole file can still hide an edit, so this is
  tamper evidence, not a signature (see README, NOT_BUILT).
- Redaction by construction: only the whitelisted FIELDS are written, and text is cut to 80
  characters. Message text, keys, tokens, rules and file contents have no field, so they
  cannot reach the journal.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
FIELDS = frozenset({
    "task_id", "approval_id", "decision", "tool", "state",
    "specialist", "reason", "count", "item", "conversation",
    "address", "seconds", "strikes",  # intrusion defence: an address is an owner-facing fact, never content
})
MAX_TEXT = 80


def _digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _clean(value: Any) -> Any:
    if isinstance(value, bool) or isinstance(value, int):
        return value
    return str(value)[:MAX_TEXT]


try:  # POSIX only; Windows uses the in-process lock only
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _last_line_at_end(fh) -> str | None:
    """The last non-empty line, read from the end of the file (no whole-file read per append)."""
    fh.seek(0, os.SEEK_END)
    pos = fh.tell()
    buf = b""
    while pos > 0:
        step = min(65536, pos)
        pos -= step
        fh.seek(pos)
        buf = fh.read(step) + buf
        stripped = buf.rstrip(b"\n")
        if b"\n" in stripped or pos == 0:
            break
    lines = [x for x in buf.splitlines() if x.strip()]
    return lines[-1].decode("utf-8") if lines else None

class Journal:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._prev, self._seq = self._tail()

    def _tail(self) -> tuple[str, int]:
        if not self.path.is_file():
            return GENESIS, 0
        last = None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line:
                last = line
        if last is None:
            return GENESIS, 0
        return _digest(last), json.loads(last)["seq"]

    def append(self, who: str, event: str, **fields: Any) -> dict[str, Any]:
        """One line, written atomically. The thread lock serves threads in this process, and flock serves other
        processes. Under both, the tail is read again, so concurrent writers never share a sequence number,
        never fork the chain, and never drop a line."""
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _lock_for(self.path):
            with open(self.path, "a+b") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    last = _last_line_at_end(fh)
                    if last is None:
                        prev, seq = GENESIS, 0
                    else:
                        prev, seq = _digest(last), json.loads(last)["seq"]
                    _refuse_if_out_of_step(self.path, last, prev, seq)  # never extend a journal that lost lines
                    record = {
                        "seq": seq + 1,
                        "ts": round(time.time(), 3),
                        "who": str(who)[:64],
                        "event": str(event)[:40],
                        **clean,
                        "prev": prev,
                    }
                    line = json.dumps(record, sort_keys=True)
                    fh.seek(0, os.SEEK_END)
                    fh.write((line + "\n").encode("utf-8"))
                    fh.flush()
                    os.fsync(fh.fileno())
                    _write_head(self.path, record["seq"], _digest(line), _key_for(self.path, create=True))
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self._seq, self._prev = record["seq"], _digest(line)
        return record


def head_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".head")


class JournalBroken(RuntimeError):
    """The journal does not match its head: lines were cut, or the head was removed. Nothing is appended."""


def _refuse_if_out_of_step(path: Path, last: str | None, prev: str, seq: int) -> None:
    key = _key_for(path, create=False)
    head = head_path(path)
    if key is None:
        return  # a journal with no key is the legacy form; it is checked by verify() alone
    if not head.is_file():
        if last is not None:
            raise JournalBroken("the journal has lines but its head is missing; nothing was written")
        return
    try:
        saved = json.loads(head.read_text(encoding="utf-8"))
    except ValueError:
        raise JournalBroken("the journal head is unreadable; nothing was written") from None
    if saved.get("seq") != seq or saved.get("hash") != prev or \
            not hmac.compare_digest(str(saved.get("mac", "")), _mac(key, seq, prev)):
        raise JournalBroken("the journal does not match its head; nothing was written")


def key_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".key")


def _key_for(path: str | Path, create: bool) -> bytes | None:
    """The secret that signs the head. Created once, owner-only. Without it, nobody can write a head
    that verify() accepts, so re-chaining an edited journal is detected."""
    kp = key_path(path)
    if kp.is_file():
        return kp.read_bytes()
    if not create:
        return None
    fd = os.open(kp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(secrets.token_hex(32).encode("ascii"))  # text, so every tool can read the file
    return kp.read_bytes()


def _mac(key: bytes, seq: int, digest: str) -> str:
    return hmac.new(key, f"{seq}:{digest}".encode("ascii"), hashlib.sha256).hexdigest()


def _write_head(path: str | Path, seq: int, digest: str, key: bytes) -> None:
    """The head (last seq, its hash, and a MAC keyed by the secret) lives in its own file, replaced atomically
    on every append. A line dropped from the end, a rewritten chain, or a deleted journal no longer verifies."""
    head = head_path(path)
    tmp = head.with_name(head.name + ".tmp")
    tmp.write_text(json.dumps({"seq": seq, "hash": digest, "mac": _mac(key, seq, digest)}), encoding="utf-8")
    os.replace(tmp, head)


def verify(path: str | Path) -> tuple[bool, int]:
    """(True, records) when the chain and the separate head agree. (False, last good seq) otherwise.

    A journal with no head file (written before heads existed) is checked by its chain alone."""
    p = Path(path)
    head = head_path(p)
    key = _key_for(p, create=False)
    if not p.is_file():
        # A journal that once had a head or a key and now has no log was deleted: that is not intact.
        return (not head.exists() and key is None), 0
    prev, seq = GENESIS, 0
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            return False, seq
        if record.get("seq") != seq + 1 or record.get("prev") != prev:
            return False, seq
        seq += 1
        prev = _digest(line)
    if key is not None and not head.is_file():
        return False, seq  # the key exists, so a head was written: a missing head means it was removed
    if head.is_file():
        try:
            saved = json.loads(head.read_text(encoding="utf-8"))
        except ValueError:
            return False, seq
        if saved.get("seq") != seq or saved.get("hash") != prev:
            return False, seq  # the file lost lines from its end, or was rewritten behind the head
        if key is None:
            return False, seq  # a head with no key cannot be checked: refuse, never accept
        if not hmac.compare_digest(str(saved.get("mac", "")), _mac(key, seq, prev)):
            return False, seq  # re-chained by someone without the key
    return True, seq
