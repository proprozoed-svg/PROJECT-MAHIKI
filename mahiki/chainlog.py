"""A hash-chained JSON-lines log for records that are not journal events (the audit file).

Each line holds the record plus seq, prev (the digest of the line before) and digest (SHA-256 of the
record with its seq and prev). verify_log() recomputes every link, so an edited, deleted or reordered line
is found. Writers take the same cross-process lock the journal uses (POSIX and Windows).

The head file says where the log must end, signed with a key kept outside the data folder. It is written
twice per line: first with the line that is about to be written as `next`, then as settled. A crash at any
point therefore leaves a log that matches its head, and an unsigned extra line never does.

The key folder also records where each log ended (logregister.py), so a log deleted together with its head is found.

Limit: whoever can read the key can forge a head.
Lines written before chaining existed (no digest) are tolerated only at the top of the file.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from . import logregister
from .journal import file_lock, last_span, missing_final_newline, quarantine
from .serverkey import key_path, load_key

GENESIS = "0" * 64


class ChainBroken(RuntimeError):
    """The log does not match its head (deleted, cut, or replaced). The writer refuses to extend it, so a
    reset has to remove the head and key too, which is a visible act."""


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


KEY_NAME, KEY_ENV = logregister.AUDIT_KEY


def audit_key_path() -> Path:
    """Where the audit head key lives: MAHIKI_AUDIT_KEY, else the OS config folder. Never a user's data folder,
    so someone who can write a data folder cannot re-sign its head."""
    return key_path(KEY_NAME, KEY_ENV)


def _head_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


def _mac(key: bytes, body: dict[str, Any]) -> str:
    return hmac.new(key, json.dumps(body, sort_keys=True).encode("utf-8"), hashlib.sha256).hexdigest()


def _write_head(path: Path, key: bytes, seq: int, digest: str, following: str | None = None) -> None:
    """Replace the head: the log ends at (seq, digest), or one line later at `following` when that is given."""
    body = {"seq": seq, "digest": digest, "next": following}
    head = _head_path(path)
    tmp = head.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({**body, "mac": _mac(key, body)}))
        if following is not None:  # this one must be on disk before the line is
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, head)


def _head_matches(path: Path, key: bytes, seq: int, digest: str) -> bool:
    """Does the signed head say the log ends here? Raises OSError or ValueError when it cannot be read."""
    if not _head_path(path).is_file():  # missing, or a pipe that a read would wait on forever
        raise FileNotFoundError(_head_path(path))
    head = json.loads(_head_path(path).read_text(encoding="utf-8"))
    if not isinstance(head, dict):
        raise ValueError("head is not an object")
    body = {name: head.get(name) for name in ("seq", "digest", "next")}
    if not hmac.compare_digest(str(head.get("mac", "")), _mac(key, body)):
        return False
    if (body["seq"], body["digest"]) == (seq, digest):
        return True
    return body["next"] is not None and (body["seq"] + 1, body["next"]) == (seq, digest)


def _check_head(path: Path, key: bytes, prev: str, seq: int) -> None:
    """Refuse to append when the log, its head and its record disagree (checked under the file lock)."""
    wrong = logregister.problem(path, seq, prev, lambda n: _line_digest(path, n))
    if wrong:
        raise ChainBroken(f"{path.name}: {wrong}; not appending")
    if not _head_path(path).is_file():
        if seq:
            raise ChainBroken(f"{path.name}: its signed head is missing; not appending")
        return
    try:
        ok = _head_matches(path, key, seq, prev)
    except (OSError, ValueError, TypeError):
        raise ChainBroken(f"{path.name}: head is unreadable; not appending") from None
    if not ok:
        raise ChainBroken(f"{path.name} does not match its head (cut, deleted or replaced); not appending")


def _line_digest(path: Path, number: int) -> str | None:
    """The digest of the chained line with this number."""
    with path.open("rb") as fh:
        for raw in fh:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and line.get("seq") == number and "digest" in line:
                return str(line["digest"])
    return None


class ChainLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            return self.append_locked(record)

    def check(self) -> None:
        """Raise what append() would raise for a damaged log, without writing a line."""
        with file_lock(self.path.with_name(self.path.name + ".lock")):
            prev, seq = self._end()
            _check_head(self.path, load_key(KEY_NAME, KEY_ENV, create=not _head_path(self.path).is_file()), prev, seq)

    def append_locked(self, record: dict[str, Any], restart: bool = False) -> dict[str, Any]:
        """append() for a caller that already holds the log's lock (recovery). `restart` is for the first line after
        a damaged log was set aside: the old record still stands then, and this line replaces it."""
        prev, seq = self._end()
        # A log that already has a head must be signed with the same key: a missing key is not remade.
        key = load_key(KEY_NAME, KEY_ENV, create=not _head_path(self.path).is_file())
        if not restart:
            _check_head(self.path, key, prev, seq)
        body = {**record, "seq": seq + 1, "prev": prev}
        line = {**body, "digest": _digest(body)}
        _write_head(self.path, key, seq, prev, following=line["digest"])
        with self.path.open("ab") as fh:
            fh.write((json.dumps(line, sort_keys=True, default=str) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        _write_head(self.path, key, line["seq"], line["digest"])
        logregister.record(self.path, line["seq"], line["digest"])
        return line

    def _end(self) -> tuple[str, int]:
        """The digest and seq of the last line. A last line cut off by a crash is moved to <log>.torn first;
        the head still names the line before it, so the check that follows sees a whole log."""
        while (span := last_span(self.path)) is not None:
            start, raw = span
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if missing_final_newline(self.path):  # whole, but its newline was lost
                    with self.path.open("ab") as fh:
                        fh.write(b"\n")
                if "digest" not in parsed:
                    break  # a line from before chaining: the chain starts after it
                return parsed["digest"], int(parsed["seq"])
            except (ValueError, TypeError):
                quarantine(self.path, start, raw)
        return GENESIS, 0


def verify_log(path: str | Path) -> tuple[bool, int]:
    """(intact, number of chained lines). Recomputes every digest and link, then checks the head: when a head
    exists, its HMAC must verify and the log must still reach its seq and digest. Missing file, missing key, or
    a shorter file than the head all fail."""
    path = Path(path)
    head_file = _head_path(path)
    if not path.is_file():
        if head_file.is_file():
            return False, 0  # the log was deleted after it had a head
        return logregister.problem(path, 0, GENESIS, lambda n: None) is None, 0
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
    if logregister.problem(path, seq, prev, lambda n: _line_digest(path, n)):
        return False, seq
    if not head_file.is_file():
        return seq == 0, seq  # every chained line is written with a head, so a missing head was removed
    try:
        return _head_matches(path, load_key(KEY_NAME, KEY_ENV), seq, prev), seq
    except (OSError, ValueError, TypeError):
        return False, seq  # the head or its key is gone or unreadable
