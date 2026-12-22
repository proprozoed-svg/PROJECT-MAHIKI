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
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

GENESIS = "0" * 64
FIELDS = frozenset({
    "task_id", "approval_id", "decision", "tool", "state",
    "specialist", "reason", "count", "item", "conversation",
})
MAX_TEXT = 80


def _digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _clean(value: Any) -> Any:
    if isinstance(value, bool) or isinstance(value, int):
        return value
    return str(value)[:MAX_TEXT]


class Journal:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The real position is read under the lock on every append. Nothing is read or repaired here,
        # so opening a journal can never fail, even when its last line was cut off.
        self._prev, self._seq = GENESIS, 0

    def _tail(self) -> tuple[str, int]:
        """The chain position at the end of the file. Read from the file each time, because another
        process (the server, or a CLI command) may have appended since this object was made.
        Must be called under the file lock. A last line that is cut off (a crash or a full disk
        mid-write) is moved to <journal>.torn, so the chain stays whole and the server keeps running.
        `mahiki doctor` reports it."""
        while True:
            span = last_span(self.path)
            if span is None:
                return GENESIS, 0
            start, raw = span
            try:
                text = raw.decode("utf-8")
                record = json.loads(text)
                return _digest(text), int(record["seq"])
            except (ValueError, KeyError, TypeError):
                quarantine(self.path, start, raw)

    def append(self, who: str, event: str, **fields: Any) -> dict[str, Any]:
        """One line, written atomically. The thread lock serves threads in this process, and flock serves other
        processes. Under both, the tail is read again, so concurrent writers never share a sequence number,
        never fork the chain, and never drop a line."""
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
        # The lock covers reading the tail, writing the line and the head, so no other process or
        # thread can append between them. Without it two writers could both use the same position.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            self._prev, self._seq = self._tail()
            self._seq += 1
            record = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "who": str(who)[:64],
                "event": str(event)[:40],
                **clean,
                "prev": self._prev,
            }
            line = json.dumps(record, sort_keys=True)
            prefix = "\n" if missing_final_newline(self.path) else ""
            with self.path.open("a", encoding="utf-8") as fh:  # append only
                fh.write(prefix + line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._prev = _digest(line)
            _write_head(self.path, record["seq"], self._prev)
        return record


@contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """An exclusive lock held across processes. fcntl.flock on POSIX, msvcrt.locking on Windows.
    Both are standard library. The lock file is separate from the journal and is never written to."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            while True:  # LK_LOCK retries for about ten seconds, then raises; loop until we get it
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.01)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def last_span(path: Path) -> tuple[int, bytes] | None:
    """(byte offset, bytes) of the last non-empty line, read from the end. None when the file is
    missing or has no content."""
    if not path.is_file():
        return None
    with path.open("rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        buf = b""
        while True:
            if pos == 0 and not buf:
                return None
            step = min(4096, pos)
            pos -= step
            fh.seek(pos)
            buf = fh.read(step) + buf
            body = buf.rstrip(b"\r\n")
            if not body and pos > 0:
                continue
            idx = body.rfind(b"\n")
            if idx == -1 and pos > 0:
                continue
            start = pos + idx + 1 if idx != -1 else 0
            line = body[idx + 1:] if idx != -1 else body
            return (start, line) if line.strip() else None


def missing_final_newline(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    with path.open("rb") as fh:
        fh.seek(-1, os.SEEK_END)
        return fh.read(1) != b"\n"


def quarantine(path: Path, start: int, fragment: bytes) -> None:
    """Move a cut-off last line aside. Kept in <journal>.torn for a person to read; never parsed."""
    side = path.with_name(path.name + ".torn")
    with side.open("ab") as fh:
        fh.write(fragment + b"\n")
    with path.open("r+b") as fh:
        fh.truncate(start)


def head_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".head")


def _write_head(path: str | Path, seq: int, digest: str) -> None:
    """The head (last seq and its hash) lives in its own file, replaced atomically on every append.
    A line dropped from the end of the journal then no longer matches it, and verify() reports that."""
    head = head_path(path)
    tmp = head.with_name(head.name + ".tmp")
    tmp.write_text(json.dumps({"seq": seq, "hash": digest}), encoding="utf-8")
    os.replace(tmp, head)


def verify(path: str | Path) -> tuple[bool, int]:
    """(True, records) when the chain and the separate head agree. (False, last good seq) otherwise.

    A journal with records but no head file is a failure: the head is what catches lines cut from the end."""
    p = Path(path)
    if not p.is_file():
        return True, 0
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
    head = head_path(p)
    if not head.is_file():
        return (seq == 0), seq
    try:
        saved = json.loads(head.read_text(encoding="utf-8"))
    except ValueError:
        return False, seq
    if saved.get("seq") != seq or saved.get("hash") != prev:
        return False, seq  # the file lost lines from its end, or was rewritten behind the head
    return True, seq
