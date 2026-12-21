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
        self._prev, self._seq = self._tail()

    def _tail(self) -> tuple[str, int]:
        """The chain position at the end of the file. Read from the file each time, because another
        process (the server, or a CLI command) may have appended since this object was made."""
        line = _last_line(self.path)
        if line is None:
            return GENESIS, 0
        text = line.decode("utf-8")
        return _digest(text), json.loads(text)["seq"]

    def append(self, who: str, event: str, **fields: Any) -> dict[str, Any]:
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
        # The lock covers reading the tail, writing the line and the head, so no other process or
        # thread can append between them. Without it two writers could both use the same position.
        with _file_lock(self.path.with_name(self.path.name + ".lock")):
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
            with self.path.open("a", encoding="utf-8") as fh:  # append only
                fh.write(line + "\n")
            self._prev = _digest(line)
            _write_head(self.path, record["seq"], self._prev)
        return record


@contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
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


def _last_line(path: Path) -> bytes | None:
    """The last non-empty line of a file, read from its end. None when the file is missing or empty."""
    if not path.is_file():
        return None
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        buf = b""
        while pos > 0:
            step = min(4096, pos)
            pos -= step
            fh.seek(pos)
            buf = fh.read(step) + buf
            body = buf.rstrip(b"\r\n")
            if b"\n" in body:
                return body.rsplit(b"\n", 1)[1] or None
        return buf.rstrip(b"\r\n") or None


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

    A journal with no head file (written before heads existed) is checked by its chain alone."""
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
    if head.is_file():
        try:
            saved = json.loads(head.read_text(encoding="utf-8"))
        except ValueError:
            return False, seq
        if saved.get("seq") != seq or saved.get("hash") != prev:
            return False, seq  # the file lost lines from its end, or was rewritten behind the head
    return True, seq
