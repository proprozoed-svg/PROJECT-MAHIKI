"""Append-only journal: who, what, why, and which approval, one JSON line per event.

- Append only. This module has no way to edit or remove a line.
- Each line stores the SHA-256 of the line before it. verify() finds any edit, reorder, or
  deleted line. The head file says where the chain ends. With the server key it is signed, so a
  person who rewrites the whole file, or cuts its end, cannot make the head agree. The key folder also
  records where each signed journal ended (logregister.py), so deleting the file and its head shows too.
- Redaction by construction: only the whitelisted FIELDS are written, and text is cut to 80
  characters. Message text, keys, tokens, rules and file contents have no field, so they
  cannot reach the journal.
"""
from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import logregister

GENESIS = "0" * 64
FIELDS = frozenset({
    "task_id", "approval_id", "decision", "tool", "state",
    "specialist", "reason", "count", "item", "conversation",
    "address", "seconds", "strikes", "digest",  # intrusion defence: an address is a fact for the owner, never content
})
MAX_TEXT = 80


class JournalError(Exception):
    """The head does not match the journal (or is unsigned when the server key is known). Refuse to open."""


def head_mac(key: bytes, name: str, seq: int, digest: str) -> str:
    """Keyed HMAC over the head, bound to the file name so a head cannot be moved to another journal."""
    return hmac.new(key, f"{name}|{seq}|{digest}".encode("utf-8"), hashlib.sha256).hexdigest()


def _digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _line_digest(path: Path, number: int) -> str | None:
    """The digest of one line, counted from 1."""
    with path.open(encoding="utf-8") as fh:
        line = next(itertools.islice(fh, number - 1, None), None)
    return None if line is None else _digest(line.rstrip("\r\n"))


def _clean(value: Any) -> Any:
    if isinstance(value, bool) or isinstance(value, int):
        return value
    return str(value)[:MAX_TEXT]


class Journal:
    def __init__(self, path: str | Path, key: bytes | None = None, adopt: bool = False,
                 adopt_headless: bool = False) -> None:
        """With a server key, the head must be signed by it, and an unsigned or mismatched head is refused.
        `adopt=True` is only for `python -m mahiki sign-journals`: it signs a legacy head whose chain checks out."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key = key
        self._prev, self._seq = GENESIS, 0
        if key is not None:  # without a key nothing is checked or repaired here; append() reads the position
            with self._lock():
                self._prev, self._seq = self._tail()
                self._check_head(adopt, adopt_headless)

    def _lock(self):
        return file_lock(self.path.with_name(self.path.name + ".lock"))

    def _check_head(self, adopt: bool = False, adopt_headless: bool = False) -> None:
        """The signed head must end where the journal ends. Called under the lock, on open and before each
        append, so lines changed by hand while the server runs are never signed over."""
        name, head = self.path.name, read_head(self.path)
        wrong = logregister.problem(self.path, self._seq, self._prev, lambda n: _line_digest(self.path, n))
        if wrong:
            raise JournalError(f"{name}: {wrong}. Refusing to use it")
        if logregister.recorded(self.path) is not None:
            adopt = adopt_headless = False  # it was signed before, so an unsigned head on it is damage
        self._check_signed(name, head, adopt, adopt_headless)
        if logregister.recorded(self.path) is None:
            try:
                logregister.record(self.path, self._seq, self._prev)
            except OSError as exc:
                raise JournalError(f"cannot record {name} in {logregister.folder()} ({exc.strerror or exc}). This account "
                                   f"must be able to write there; {logregister.ENV} names another folder") from None

    def _check_signed(self, name: str, head: dict[str, Any] | None, adopt: bool, adopt_headless: bool) -> None:
        if head is None:
            if head_path(self.path).exists():
                raise JournalError(f"the head of {name} is unreadable: refusing to use it")
            if self._seq and adopt_headless and verify_chain(self.path.read_text(encoding="utf-8"))[0]:
                _write_head(self.path, self._seq, self._prev, self.key)  # the owner vouches for where it ends
            elif self._seq:
                raise JournalError(f"{name} has lines but no head: refusing to use it. "
                                   "If this install is from before journals had heads, run "
                                   "`python -m mahiki sign-journals --without-head` once.")
            return
        if head_ends_at(head, name, self._seq, self._prev, self.key):
            return
        if "mac" in head:
            raise JournalError(f"the head of {name} does not match the journal, or is not signed by this server: "
                               "refusing to use it")
        if not head_ends_at(head, name, self._seq, self._prev):
            raise JournalError(f"the head of {name} does not match the journal: refusing to use it")
        if not adopt:
            raise JournalError(f"the head of {name} is not signed by the server key: refusing to use it. "
                               "After an upgrade, run `python -m mahiki sign-journals` once.")
        if not verify(self.path)[0]:
            raise JournalError(f"the chain of {name} is broken: nothing signed")
        _write_head(self.path, self._seq, self._prev, self.key)  # a legacy head whose whole chain checks out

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

    def check(self) -> None:
        """Raise what append() would raise for a damaged journal, without writing a line."""
        if self.key is not None:
            with self._lock():
                self._prev, self._seq = self._tail()
                self._check_head()

    def append(self, who: str, event: str, **fields: Any) -> dict[str, Any]:
        """One line, written atomically. The lock covers reading the tail, writing the line and the head, so
        writers in other threads and processes never share a sequence number, fork the chain or drop a line.
        The head names the new line before it is written, so a crash in between leaves both agreeing."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock():
            return self._append_locked(who, event, fields)

    def _append_locked(self, who: str, event: str, fields: dict[str, Any], restart: bool = False) -> dict[str, Any]:
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
        self._prev, self._seq = self._tail()
        if self.key is not None and not restart:
            self._check_head()
        record = {
            "seq": self._seq + 1,
            "ts": round(time.time(), 3),
            "who": str(who)[:64],
            "event": str(event)[:40],
            **clean,
            "prev": self._prev,
        }
        line = json.dumps(record, sort_keys=True)
        _write_head(self.path, self._seq, self._prev, self.key, following=_digest(line))
        prefix = "\n" if missing_final_newline(self.path) else ""
        with self.path.open("a", encoding="utf-8") as fh:  # append only
            fh.write(prefix + line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._prev, self._seq = _digest(line), record["seq"]
        _write_head(self.path, self._seq, self._prev, self.key)
        if self.key is not None:
            logregister.record(self.path, self._seq, self._prev)
        return record


def start_fresh(path: str | Path, key: bytes, who: str, event: str, **fields: Any) -> None:
    """The first line of a new journal, for a caller that already holds its lock (recovery). The record of the old
    one stands until this line is on disk, and is then replaced, so a crash never leaves the loss unmentioned."""
    journal = Journal(path)  # no key yet: nothing is locked or checked here
    journal.key = key
    journal._append_locked(who, event, fields, restart=True)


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


def _write_head(path: str | Path, seq: int, digest: str, key: bytes | None = None,
                following: str | None = None) -> None:
    """The head (last seq and its hash) lives in its own file, replaced atomically. A line dropped from the
    end of the journal then no longer matches it, and verify() reports that. `following` is the hash of the
    line about to be written: that head goes to disk before the line does."""
    head = head_path(path)
    tmp = head.with_name(head.name + ".tmp")
    body: dict[str, Any] = {"seq": seq, "hash": digest}
    if following is not None:
        body["next"] = following
    if key is not None:
        body["mac"] = head_mac(key, Path(path).name, seq, digest)
        if following is not None:
            body["next_mac"] = head_mac(key, Path(path).name, seq + 1, following)
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(body))
        if following is not None:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, head)


def read_head(path: str | Path) -> dict[str, Any] | None:
    """The head of a journal, or None when it is missing or not readable as one."""
    try:
        if not head_path(path).is_file():  # missing, or a pipe that a read would wait on forever
            return None
        saved = json.loads(head_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or type(saved.get("seq")) is not int or not isinstance(saved.get("hash"), str):
        return None
    return saved


def head_ends_at(head: dict[str, Any], name: str, seq: int, digest: str, key: bytes | None = None) -> bool:
    """Does this head say the journal ends at (seq, digest)? With a key, that claim must also be signed."""
    if (head["seq"], head["hash"]) == (seq, digest):
        mac = head.get("mac")
    elif (head["seq"] + 1, head.get("next")) == (seq, digest):  # written, but not settled before a crash
        mac = head.get("next_mac")
    else:
        return False
    return key is None or hmac.compare_digest(str(mac), head_mac(key, name, seq, digest))


def verify(path: str | Path, key: bytes | None = None) -> tuple[bool, int]:
    """(True, records) when the chain and the separate head agree. (False, last good seq) otherwise.

    A journal with records but no head file is a failure: the head is what catches lines cut from the end.
    With a key, the head must be signed by it."""
    p = Path(path)
    if not p.is_file():  # a head or a record with no journal means the journal was removed
        return not head_path(p).is_file() and not (key and logregister.problem(p, 0, GENESIS, lambda n: None)), 0
    ok, seq, prev = verify_chain(p.read_text(encoding="utf-8"))
    if not ok:
        return False, seq
    if key is not None and logregister.problem(p, seq, prev, lambda n: _line_digest(p, n)):
        return False, seq
    head = read_head(p)
    if head is None:
        return seq == 0 and not head_path(p).is_file(), seq
    return head_ends_at(head, p.name, seq, prev, key), seq


def verify_chain(text: str) -> tuple[bool, int, str]:
    """(whole, last good seq, hash of that line) for the lines alone, without their head."""
    prev, seq = GENESIS, 0
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            return False, seq, prev
        if not isinstance(record, dict) or record.get("seq") != seq + 1 or record.get("prev") != prev:
            return False, seq, prev
        seq += 1
        prev = _digest(line)
    return True, seq, prev
