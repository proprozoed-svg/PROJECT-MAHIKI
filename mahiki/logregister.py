"""Which logs exist and where each one ended, kept in the key folder, outside the data folder.

A log and its signed head sit side by side in the data folder. Someone who can write there can delete both, or put an
older pair back, and nothing in that folder shows it. So every signed log is also recorded here: one small signed file
per log with its path, last line number and digest. A log that is missing, shorter than its record, or has another
line at the recorded number was deleted or replaced, and is refused like any other damaged log.

- The record is written after the line is on disk. A crash in between leaves the record one line behind, which is fine:
  a log may be ahead of its record, never behind it.
- Once a log is recorded it was signed, so an unsigned head on it is damage, never "from before signing".
- Only a restore and deleting an account forget a record. Both are owner actions.
- Records go by the log's path. The folder's id (home.id) is recorded with its path too, so when a data folder is moved
  or renamed, its records follow it at the next start and a log deleted before the move is still missed.
- Recovery replaces a record only after the new log's first line is on disk.

The folder is `log-heads` beside the audit key, or MAHIKI_LOG_REGISTER.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import tempfile
from pathlib import Path
from typing import Callable

from .serverkey import key_path, load_key

ENV = "MAHIKI_LOG_REGISTER"
FOLDER = "log-heads"
HOME = "home:"  # the record of a data folder: its id, and its path in place of a digest
AUDIT_KEY = ("audit.key", "MAHIKI_AUDIT_KEY")


class RegisterError(OSError):
    """The record of a log cannot be read or trusted."""


def folder() -> Path:
    given = os.environ.get(ENV)
    return Path(given) if given else key_path(*AUDIT_KEY).parent / FOLDER


def normal(path: str | Path) -> str:
    # Links are not followed: a user's folder swapped for a link to an empty one must not look like a new log.
    return os.path.normcase(os.path.abspath(path))


def _file(name: str) -> Path:
    return folder() / (hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:40] + ".json")


def _mac(name: str, seq: int, digest: str, create: bool = False) -> str:
    body = json.dumps(["log-head", name, seq, digest])
    return hmac.new(load_key(*AUDIT_KEY, create=create), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _read(file: Path) -> tuple[str, int, str]:
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
        name, seq, digest = saved["path"], saved["seq"], saved["digest"]
        if type(seq) is not int or not hmac.compare_digest(str(saved["mac"]), _mac(name, seq, digest)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise RegisterError(f"the record {file.name} in {file.parent} is unreadable or not signed by this server") from None
    return name, seq, digest


def recorded(path: str | Path) -> tuple[int, str] | None:
    """(last line number, its digest) as recorded, or None for a log that was never recorded."""
    file = _file(normal(path))
    return _read(file)[1:] if file.exists() else None


def problem(path: str | Path, seq: int, digest: str, at: Callable[[int], str | None]) -> str | None:
    """Why a log that ends at (seq, digest) cannot be the recorded one, or None. `at` gives the digest of one line of
    the log; it is asked only when the log is ahead of its record, to see that the recorded line is still in it."""
    try:
        known = recorded(path)
    except RegisterError as exc:
        return str(exc)
    if known is None or (seq, digest) == known:
        return None
    if seq > known[0] and (known[0] == 0 or at(known[0]) == known[1]):
        return None
    if seq >= known[0]:
        return f"line {known[0]} is not the one this server wrote: the log was replaced"
    return f"it ends at line {seq}, but this server wrote {known[0]}: the log was deleted, cut or replaced"


def record(path: str | Path, seq: int, digest: str, durable: bool = True) -> None:
    """Note where a log ends now. Raises OSError when the folder cannot be written."""
    _write(normal(path), seq, digest, durable)


def _write(name: str, seq: int, digest: str, durable: bool = True) -> None:
    file = _file(name)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = {"path": name, "seq": seq, "digest": digest, "mac": _mac(name, seq, digest, create=True)}
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=file.stem, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(body, fh)
            if durable:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def forget(path: str | Path) -> None:
    _file(normal(path)).unlink(missing_ok=True)


def _all() -> dict[str, tuple[int, str]]:
    """Every readable record. An unreadable one is left out here; its log is refused when it is opened."""
    where, found = folder(), {}
    for file in sorted(where.glob("*.json")) if where.is_dir() else []:
        with contextlib.suppress(RegisterError):
            name, seq, digest = _read(file)
            found[name] = (seq, digest)
    return found


def under(root: str | Path) -> dict[Path, int]:
    """Every recorded log inside a folder, with the number of lines it had."""
    base = normal(root) + os.sep
    return {Path(name): seq for name, (seq, _) in _all().items() if name.startswith(base)}


def bind(home: str | Path, home_id: str) -> None:
    """Note that the data with this id lives here now."""
    _write(HOME + home_id, 0, normal(home))


def _moved_from(here: str, home_id: str, accounts: set[str], known: dict[str, tuple[int, str]]) -> str | None:
    """Where this data was before, or None. By its id; and when that id is new, by a recorded folder that held logs of
    the same accounts, first of all one that holds no data any more."""
    if HOME + home_id in known:
        return known[HOME + home_id][1]
    homes = {path for name, (_, path) in known.items() if name.startswith(HOME)}
    for old in sorted(homes, key=lambda path: (os.path.isfile(os.path.join(path, "users.db")), path)):
        users = os.path.join(old, "users") + os.sep
        if old != here and any(
                name.startswith(users) and name[len(users):].split(os.sep)[0] in accounts for name in known):
            return old
    return None


def settle(home: str | Path, home_id: str, accounts: set[str]) -> None:
    """Called before the logs in a data folder are opened. When the folder was somewhere else last time, the records
    made there are copied to its new place, where it has none. The old ones go once the old folder is gone."""
    here, known = normal(home), _all()
    if (_file(HOME + home_id).exists() and HOME + home_id not in known) or (not known and any(folder().glob("*.json"))):
        return  # the records cannot be read (their key is gone or changed): opening the logs says so
    old = _moved_from(here, home_id, accounts, known)
    if old is not None and old != here:
        # When the folder cannot be written, opening the logs fails too and names it.
        same = os.path.isdir(old) and os.path.samefile(old, here)  # one folder under two names, through a link
        for name, (seq, digest) in known.items():
            if name.startswith(old + os.sep):
                new = here + name[len(old):]
                if new not in known or (same and seq > known[new][0]):
                    _write(new, seq, digest)
    if known.get(HOME + home_id) != (0, here):
        bind(home, home_id)
    if old is not None and old != here and not os.path.lexists(old):
        forget_under(old)


def missing(root: str | Path) -> dict[Path, int]:
    """Recorded logs inside a folder that had lines and are gone."""
    return {path: seq for path, seq in under(root).items() if seq and not path.is_file()}


def forget_under(root: str | Path) -> None:
    for path in under(root):
        forget(path)
