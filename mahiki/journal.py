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

import contextlib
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
    "address", "seconds", "strikes", "digest",  # intrusion defence: an address is an owner-facing fact, never content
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
        self._prev, self._seq = GENESIS, 0

    def append(self, who: str, event: str, **fields: Any) -> dict[str, Any]:
        """One line, written atomically. Before the line is written, a signed PENDING head names the line that
        will follow. After it is written, the signed HEAD is moved on. A crash in between is recovered by the
        next append (the pending head is promoted, or a half-written last line is cut). A line that no signed
        head or pending head covers is never accepted."""
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _lock_for(self.path):
            with open(self.path, "a+b") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    last, prev, seq = _recover(self.path, fh)
                    record = {
                        "seq": seq + 1,
                        "ts": round(time.time(), 3),
                        "who": str(who)[:64],
                        "event": str(event)[:40],
                        **clean,
                        "prev": prev,
                    }
                    line = json.dumps(record, sort_keys=True)
                    key = _key_for(self.path, create=True)
                    _write_signed(_pending_path(self.path), record["seq"], _digest(line), key)
                    fh.seek(0, os.SEEK_END)
                    fh.write((line + "\n").encode("utf-8"))
                    fh.flush()
                    os.fsync(fh.fileno())
                    _write_head(self.path, record["seq"], _digest(line), key)
                    _remove_quietly(_pending_path(self.path))
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self._seq, self._prev = record["seq"], _digest(line)
        return record


class JournalBroken(RuntimeError):
    """The journal does not match its signed heads: lines were cut, edited or removed. Nothing is appended."""


def head_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".head")


def _pending_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".pending")


def _legacy_key_path(path: str | Path) -> Path:
    """Where older versions kept the key: beside the log. Anyone who can write the data folder can read it."""
    p = Path(path)
    return p.with_name(p.name + ".key")


def key_path(path: str | Path) -> Path:
    """The signing key for one journal. It lives in the OS config folder, not beside the log, so whoever can
    edit the data folder cannot re-sign it. One file per journal, named by a hash of its full path."""
    from .chainlog import audit_key_path  # the same config folder rules as the audit key
    resolved = str(Path(path).resolve())
    name = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:40] + ".key"
    return audit_key_path().parent / "journals" / name


def _write_secret(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, target)


def _key_for(path: str | Path, create: bool) -> bytes | None:
    """The signing key. An older version's key beside the log is moved to the config folder on first use."""
    kp = key_path(path)
    legacy = _legacy_key_path(path)
    if kp.is_file():
        return kp.read_bytes()
    if legacy.is_file():
        _write_secret(kp, legacy.read_bytes())
        legacy.unlink()
        return kp.read_bytes()
    if not create:
        return None
    _write_secret(kp, secrets.token_hex(32).encode("ascii"))  # text, so every tool can read the file
    return kp.read_bytes()


def _mac(key: bytes, seq: int, digest: str) -> str:
    return hmac.new(key, f"{seq}:{digest}".encode("ascii"), hashlib.sha256).hexdigest()


def _write_signed(target: Path, seq: int, digest: str, key: bytes) -> None:
    """Written in full and flushed to disk before it replaces the old file, so a power cut never leaves an empty head."""
    tmp = target.with_name(target.name + ".tmp")
    body = json.dumps({"seq": seq, "hash": digest, "mac": _mac(key, seq, digest)}).encode("utf-8")
    with open(tmp, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _write_head(path: str | Path, seq: int, digest: str, key: bytes) -> None:
    """The committed head: the last line that is known to be written in full."""
    _write_signed(head_path(path), seq, digest, key)


def _read_signed(target: Path, key: bytes) -> dict[str, Any] | None:
    """A signed head or pending head that verifies, or None (missing, unreadable, or forged)."""
    try:
        saved = json.loads(target.read_text(encoding="utf-8"))
        ok = hmac.compare_digest(str(saved.get("mac", "")), _mac(key, int(saved["seq"]), str(saved["hash"])))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return saved if ok else None


def _remove_quietly(target: Path) -> None:
    with contextlib.suppress(OSError):
        target.unlink()


def _tail_line_at_end(fh) -> tuple[str | None, bool]:
    """The last complete line and whether the file ends with a newline. Reads from the end; never the whole file."""
    fh.seek(0, os.SEEK_END)
    pos = fh.tell()
    buf = b""
    while pos > 0:
        step = min(65536, pos)
        pos -= step
        fh.seek(pos)
        buf = fh.read(step) + buf
        if buf.count(b"\n") >= 2 or pos == 0:
            break
    ends_clean = buf.endswith(b"\n") or buf == b""
    lines = [x for x in buf.split(b"\n") if x.strip()]
    if not ends_clean:
        complete = buf[: buf.rfind(b"\n") + 1] if b"\n" in buf else b""
        lines = [x for x in complete.split(b"\n") if x.strip()]
    return (lines[-1].decode("utf-8") if lines else None), ends_clean


def _recover(path: Path, fh) -> tuple[str | None, str, int]:
    """Make the file agree with its heads before a write. Returns (last line, digest of it, its seq).

    - A half-written last line (no newline) was never covered by a head, so it is cut.
    - A pending head whose line is in the file means the head was not moved on yet: it is promoted.
    - A file with no key and a plain head (older version) is accepted, and gets a key and a signed head.
    - Anything else does not match: JournalBroken, and nothing is written."""
    last, ends_clean = _tail_line_at_end(fh)
    if not ends_clean:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        cut = size
        # cut back to just after the last newline (a half-written line was never covered by a head)
        while cut > 0:
            fh.seek(max(0, cut - 65536))
            chunk = fh.read(cut - max(0, cut - 65536))
            idx = chunk.rfind(b"\n")
            if idx >= 0:
                cut = max(0, cut - 65536) + idx + 1
                break
            cut = max(0, cut - 65536)
        fh.truncate(cut)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        prev, seq = (_digest(last), json.loads(last)["seq"]) if last else (GENESIS, 0)
    except (ValueError, KeyError, TypeError):
        raise JournalBroken("the journal's last line is not valid; nothing was written") from None
    key = _key_for(path, create=False)
    head = head_path(path)
    if key is None:
        if head.is_file():
            try:
                saved = json.loads(head.read_text(encoding="utf-8"))
            except ValueError:
                raise JournalBroken("the journal head is unreadable; nothing was written") from None
            if "mac" in saved or saved.get("seq") != seq or saved.get("hash") != prev:
                raise JournalBroken("the journal does not match its head; nothing was written")
        key = _key_for(path, create=True)  # legacy journal: now signed
        _write_signed(head, seq, prev, key)
        return last, prev, seq
    committed = _read_signed(head, key) if head.is_file() else None
    if head.is_file() and committed is None:
        raise JournalBroken("the journal head is forged or unreadable; nothing was written")
    if committed is None:
        committed = {"seq": 0, "hash": GENESIS}  # no head yet: only an empty log is valid
    if committed["seq"] == seq and committed["hash"] == prev:
        return last, prev, seq
    pending = _read_signed(_pending_path(path), key)
    if pending is not None and pending["seq"] == seq and pending["hash"] == prev:
        _write_signed(head, seq, prev, key)  # the line was written and the head was not moved on: promote
        return last, prev, seq
    raise JournalBroken("the journal does not match its head; nothing was written")


def verify(path: str | Path) -> tuple[bool, int]:
    """(True, records) when the chain agrees with the signed head (or the pending head, after a crash).
    (False, last good seq) otherwise. A journal from an older version (plain head, no key) is checked by
    its chain and its plain head. A journal with no key and no head is checked by its chain alone."""
    p = Path(path)
    head = head_path(p)
    pending = _pending_path(p)
    key = _key_for(p, create=False)
    if not p.is_file():
        # Deleted: intact only if nothing was ever written for it (no head, no key, no pending head).
        existed = head.exists() or pending.exists() or key is not None or _legacy_key_path(p).exists()
        return (not existed), 0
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
    if key is None:
        if head.is_file():
            try:
                saved = json.loads(head.read_text(encoding="utf-8"))
            except ValueError:
                return False, seq
            if "mac" in saved:
                return False, seq  # a signed head with no key cannot be checked: refuse
            return (saved.get("seq") == seq and saved.get("hash") == prev), seq
        return True, seq
    if head.is_file():
        committed = _read_signed(head, key)
        if committed is None:
            return False, seq  # forged, edited, or unreadable head
        if committed["seq"] == seq and committed["hash"] == prev:
            return True, seq
        if committed["seq"] > seq:
            return False, seq  # the tail was cut off
    elif seq == 0:
        return True, 0
    else:
        # A head that was removed: the log has lines, so it fails. (A crash before the first head is
        # covered by the pending head below.)
        pass
    pend = _read_signed(pending, key) if pending.is_file() else None
    if pend is not None and pend["seq"] == seq and pend["hash"] == prev:
        return True, seq  # a line written after the last committed head: recoverable, verified
    return False, seq
