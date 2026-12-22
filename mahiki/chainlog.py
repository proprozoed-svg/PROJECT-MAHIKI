"""A hash-chained JSON-lines log for records that are not journal events (the audit file).

Each line holds the record plus seq, prev (the digest of the line before) and digest (SHA-256 of the
record with its seq and prev). verify_log() recomputes every link, so an edited, deleted or reordered line
is found. Writers take an exclusive file lock where the platform has one (POSIX), so two processes do not
fork the chain. On Windows only the in-process lock is used.

Lines written before chaining existed (no digest) are tolerated only at the top of the file. They are not
protected: a file that was unchained from the start cannot be told from one whose chain was cut off.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
from pathlib import Path
from typing import Any

try:  # POSIX only
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

GENESIS = "0" * 64


class ChainBroken(RuntimeError):
    """The log does not match its head (deleted, cut, or replaced). The writer refuses to extend it, so a
    reset has to remove the head and key too, which is a visible act."""
# The head (last seq and digest) is written beside the log after each append, with an HMAC keyed by a secret
# stored beside it (mode 0600). Truncation, deletion, or a chain recomputed by someone without the key no longer
# verifies. Limit: whoever can read the key can forge a head. This protects against casual and partial edits.
_TAIL_BYTES = 65536
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


KEY_NAME = "audit.key"


def audit_key_path() -> Path:
    """Where the audit head key lives: MAHIKI_AUDIT_KEY, else the OS config folder (never a user's data folder,
    so someone who can write a data folder cannot re-sign its head). Same place rules as the backup key."""
    given = os.environ.get("MAHIKI_AUDIT_KEY")
    if given:
        return Path(given)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "mahiki" / KEY_NAME


def _head_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


def _load_or_make_key() -> bytes:
    key_file = audit_key_path()
    if key_file.is_file():
        return bytes.fromhex(key_file.read_text(encoding="utf-8").strip())
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    tmp = key_file.with_name(key_file.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key.hex())
    os.replace(tmp, key_file)
    return key


def _read_key() -> bytes:
    return bytes.fromhex(audit_key_path().read_text(encoding="utf-8").strip())


def _mac(key: bytes, seq: int, digest: str) -> str:
    return hmac.new(key, f"{seq}:{digest}".encode("utf-8"), hashlib.sha256).hexdigest()


def _write_head(path: Path, seq: int, digest: str) -> None:
    key = _load_or_make_key()
    head = _head_path(path)
    tmp = head.with_suffix(".tmp")
    with open(tmp, "wb") as fh:  # flushed to disk before it replaces the old head
        fh.write(json.dumps({"seq": seq, "digest": digest, "mac": _mac(key, seq, digest)}).encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, head)


def _pending_path(path: Path) -> Path:
    return path.with_name(path.name + ".pending")


def _read_signed(target: Path, key: bytes) -> dict | None:
    try:
        saved = json.loads(target.read_text(encoding="utf-8"))
        ok = hmac.compare_digest(str(saved.get("mac", "")), _mac(key, int(saved["seq"]), str(saved["digest"])))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return saved if ok else None


def _cut_partial_tail(fh) -> None:
    """A line cut short by a crash has no newline. No head covers it, so it is removed before the next write."""
    fh.seek(0, os.SEEK_END)
    size = fh.tell()
    if size == 0:
        return
    fh.seek(max(0, size - _TAIL_BYTES))
    tail = fh.read()
    if tail.endswith(b"\n"):
        return
    idx = tail.rfind(b"\n")
    if idx < 0 and size > len(tail):
        raise ChainBroken("the audit log has a line too long to recover; not appending")
    fh.truncate(size - len(tail) + idx + 1)
    fh.flush()
    os.fsync(fh.fileno())


def _write_pending(path: Path, seq: int, digest: str, key: bytes) -> None:
    target = _pending_path(path)
    tmp = target.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        fh.write(json.dumps({"seq": seq, "digest": digest, "mac": _mac(key, seq, digest)}).encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _check_head(path: Path, prev: str, seq: int) -> None:
    """Make the log agree with its signed head before a write (under the file lock).

    The head is the last line known to be written in full. A PENDING head is written before each line: when a
    crash left the line written but the head not moved on, the pending head matches the line and is promoted.
    Anything else that does not match is refused, and nothing is appended."""
    head_file = _head_path(path)
    if not head_file.is_file():
        pending = _read_signed(_pending_path(path), _read_key()) if _pending_path(path).is_file() else None
        if pending is not None and pending["seq"] == seq and pending["digest"] == prev and seq > 0:
            _write_head(path, seq, prev)
            return
        if seq > 0:  # chained lines with no head: it was removed after a cut; never re-create it over them
            raise ChainBroken(f"{path.name} has lines but no head (removed or cut); not appending")
        return
    try:
        head = json.loads(head_file.read_text(encoding="utf-8"))
        key = _read_key()
        ok_mac = hmac.compare_digest(str(head.get("mac", "")), _mac(key, int(head["seq"]), str(head["digest"])))
    except (OSError, ValueError, KeyError, TypeError):
        raise ChainBroken(f"{path.name}: head or key is unreadable; not appending") from None
    if not ok_mac:
        raise ChainBroken(f"{path.name}: head is forged or edited; not appending")
    if head["seq"] == seq and head["digest"] == prev:
        return
    pending = _read_signed(_pending_path(path), key) if _pending_path(path).is_file() else None
    if pending is not None and pending["seq"] == seq and pending["digest"] == prev:
        _write_head(path, seq, prev)  # the line made it to disk; the head did not: promote
        return
    raise ChainBroken(f"{path.name} does not match its head (cut, deleted or replaced); not appending")


def _last_line(fh) -> bytes | None:
    fh.seek(0, os.SEEK_END)
    size = fh.tell()
    if size == 0:
        return None
    fh.seek(max(0, size - _TAIL_BYTES))
    tail = fh.read()
    lines = [line for line in tail.splitlines() if line.strip()]
    return lines[-1] if lines else None


class ChainLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        with _lock_for(self.path):
            with open(self.path, "a+b") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    _cut_partial_tail(fh)
                    prev, seq = GENESIS, 0
                    last = _last_line(fh)
                    if last is not None:
                        parsed = json.loads(last.decode("utf-8"))
                        if "digest" in parsed:
                            prev, seq = parsed["digest"], int(parsed["seq"])
                    _check_head(self.path, prev, seq)
                    body = {**record, "seq": seq + 1, "prev": prev}
                    line = {**body, "digest": _digest(body)}
                    key = _load_or_make_key()
                    _write_pending(self.path, line["seq"], line["digest"], key)  # signed, before the line
                    fh.seek(0, os.SEEK_END)
                    fh.write((json.dumps(line, sort_keys=True, default=str) + "\n").encode("utf-8"))
                    fh.flush()
                    os.fsync(fh.fileno())
                    _write_head(self.path, line["seq"], line["digest"])
                    _pending_path(self.path).unlink(missing_ok=True)
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return line


def verify_log(path: str | Path) -> tuple[bool, int]:
    """(intact, number of chained lines). Recomputes every digest and link, then checks the head: when a head
    exists, its HMAC must verify and the log must still reach its seq and digest. Missing file, missing key, or
    a shorter file than the head all fail."""
    path = Path(path)
    head_file = _head_path(path)
    if not path.is_file():
        if head_file.is_file():
            return False, 0  # the log was deleted after it had a head
        return True, 0
    prev, seq, chained = GENESIS, 0, False
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            return False, seq
        if "digest" not in rec:
            if chained:
                return False, seq  # an unchained line after the chain started: cut or spliced
            continue
        chained = True
        body = {k: v for k, v in rec.items() if k != "digest"}
        if rec.get("prev") != prev or rec.get("seq") != seq + 1 or rec["digest"] != _digest(body):
            return False, seq
        prev, seq = rec["digest"], seq + 1
    if not head_file.is_file() and chained:
        return False, seq  # chained lines with no head: the head was removed or never written (cut or deleted)
    if head_file.is_file():
        try:
            head = json.loads(head_file.read_text(encoding="utf-8"))
            key = _read_key()
        except (OSError, ValueError):
            return False, seq
        if not isinstance(head, dict) or not hmac.compare_digest(
                str(head.get("mac", "")), _mac(key, int(head.get("seq", -1)), str(head.get("digest", "")))):
            return False, seq  # the head was forged, or its key is gone
        if head["seq"] > seq:
            return False, seq  # the tail was cut off
        if head["seq"] == seq and head["digest"] != prev:
            return False, seq  # the chain was recomputed or edited at the head
        if head["seq"] < seq:
            return False, seq  # lines appended without updating the head (a file edit, not our writer)
    return True, seq
