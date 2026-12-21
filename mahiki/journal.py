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
import time
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
FIELDS = frozenset({
    "task_id", "approval_id", "decision", "tool", "state",
    "specialist", "reason", "count", "item", "conversation",
})
MAX_TEXT = 80


class JournalError(Exception):
    """The head does not match the journal (or is unsigned when the server key is known). Refuse to open."""


def head_mac(key: bytes, name: str, seq: int, digest: str) -> str:
    """Keyed HMAC over the head, bound to the file name so a head cannot be moved to another journal."""
    return hmac.new(key, f"{name}|{seq}|{digest}".encode("utf-8"), hashlib.sha256).hexdigest()


def _digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _clean(value: Any) -> Any:
    if isinstance(value, bool) or isinstance(value, int):
        return value
    return str(value)[:MAX_TEXT]


class Journal:
    def __init__(self, path: str | Path, key: bytes | None = None, adopt: bool = False) -> None:
        """With a server key, the head must be signed by it, and an unsigned or mismatched head is refused.
        `adopt=True` is only for `python -m mahiki sign-journals`: it signs a legacy head whose chain checks out."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key = key
        self._prev, self._seq = self._tail()
        if key is not None:
            self._adopt_head(adopt)

    def _adopt_head(self, adopt: bool) -> None:
        head = head_path(self.path)
        if not head.is_file():
            if self._seq:
                raise JournalError(f"{self.path.name} has lines but no head: refusing to open")
            return
        try:
            saved = json.loads(head.read_text(encoding="utf-8"))
        except ValueError:
            raise JournalError(f"the head of {self.path.name} is unreadable: refusing to open") from None
        if saved.get("seq") != self._seq or saved.get("hash") != self._prev:
            raise JournalError(f"the head of {self.path.name} does not match the journal: refusing to open")
        if "mac" in saved:
            expected = head_mac(self.key, self.path.name, self._seq, self._prev)
            if not hmac.compare_digest(str(saved["mac"]), expected):
                raise JournalError(f"the head of {self.path.name} is not signed by this server: refusing to open")
            return
        if not adopt:
            raise JournalError(f"the head of {self.path.name} is not signed by the server key: refusing to open. "
                               "After an upgrade, run `python -m mahiki sign-journals` once.")
        _write_head(self.path, self._seq, self._prev, self.key)  # a legacy head whose chain matched: sign it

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
        clean = {k: _clean(v) for k, v in fields.items() if k in FIELDS and v is not None}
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
        _write_head(self.path, record["seq"], self._prev, self.key)
        return record


def head_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".head")


def _write_head(path: str | Path, seq: int, digest: str, key: bytes | None = None) -> None:
    """The head (last seq and its hash) lives in its own file, replaced atomically on every append.
    A line dropped from the end of the journal then no longer matches it, and verify() reports that."""
    head = head_path(path)
    tmp = head.with_name(head.name + ".tmp")
    body = {"seq": seq, "hash": digest}
    if key is not None:
        body["mac"] = head_mac(key, Path(path).name, seq, digest)
    tmp.write_text(json.dumps(body), encoding="utf-8")
    os.replace(tmp, head)


def verify(path: str | Path, key: bytes | None = None) -> tuple[bool, int]:
    """(True, records) when the chain and the separate head agree. (False, last good seq) otherwise.

    A journal with no head file (written before heads existed) is checked by its chain alone.
    With a key, a head must carry a matching mac; an unsigned head is refused."""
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
        if key is not None:
            if "mac" not in saved or not hmac.compare_digest(
                    str(saved["mac"]), head_mac(key, p.name, seq, prev)):
                return False, seq  # unsigned, or signed by another key
    return True, seq
