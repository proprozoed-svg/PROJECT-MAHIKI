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
                    _write_head(self.path, record["seq"], _digest(line))
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self._seq, self._prev = record["seq"], _digest(line)
        return record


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
