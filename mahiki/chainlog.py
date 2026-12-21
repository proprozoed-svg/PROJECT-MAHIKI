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
import json
import os
import threading
from pathlib import Path
from typing import Any

try:  # POSIX only
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

GENESIS = "0" * 64
_TAIL_BYTES = 65536
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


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
                    prev, seq = GENESIS, 0
                    last = _last_line(fh)
                    if last is not None:
                        parsed = json.loads(last.decode("utf-8"))
                        if "digest" in parsed:
                            prev, seq = parsed["digest"], int(parsed["seq"])
                    body = {**record, "seq": seq + 1, "prev": prev}
                    line = {**body, "digest": _digest(body)}
                    fh.seek(0, os.SEEK_END)
                    fh.write((json.dumps(line, sort_keys=True, default=str) + "\n").encode("utf-8"))
                    fh.flush()
                    os.fsync(fh.fileno())
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return line


def verify_log(path: str | Path) -> tuple[bool, int]:
    """(intact, number of chained lines). Recomputes every digest and link."""
    path = Path(path)
    if not path.is_file():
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
    return True, seq
