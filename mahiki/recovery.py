"""Owner recovery: set damaged logs aside and start fresh signed ones.

A log that does not match its signed head is never extended, so sign-in, chat or tools stop until the owner acts.
Causes: lines were cut or edited, a head file was damaged, or the data was restored without its key folder.

Every log is checked, and only those that fail are touched. A failing log and its head are renamed
<name>.quarantined-<time>, never deleted or overwritten, and the first line of the new log holds the SHA-256 of the
old one. A log that was deleted (logregister.py) starts again with a line that says how many lines are gone. Money is never reset here: each credit ledger is checked and reported, and the owner decides.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from . import chainlog, journal, logregister
from .journal import file_lock


def _unused(path: Path, suffix: str) -> Path:
    candidate, n = path.with_name(path.name + suffix), 1
    while candidate.exists():
        candidate, n = path.with_name(f"{path.name}{suffix}-{n}"), n + 1
    return candidate


def _needs_signing(path: Path) -> bool:
    """A journal from before heads were signed is not damaged: `sign-journals` is the step for it."""
    head = journal.read_head(path)
    return (head is not None and "mac" not in head and logregister.recorded(path) is None
            and journal.verify(path)[0])


def record_logs(home: str | Path) -> None:
    """Record every signed log that has no record yet: after an upgrade, a move or a restore. A damaged log is
    recorded as it is; its own check still refuses it."""
    from .credit import DB_FILE, last_entry

    home = Path(home)
    for path in [home / "auth.jsonl", home / "notify" / "audit.jsonl", *sorted((home / "users").glob("*/*"))]:
        if path.is_symlink() or not path.is_file():
            continue
        if path.name in ("auth.jsonl", "journal.jsonl"):
            signed = "mac" in (journal.read_head(path) or {})
            end = journal.Journal(path)._tail
        elif path.name == "audit.jsonl":
            signed, end = journal.head_path(path).is_file(), chainlog.ChainLog(path)._end
        elif path.name == DB_FILE:
            signed, end = True, lambda path=path: last_entry(path)
        else:
            continue
        try:
            if signed and logregister.recorded(path) is None:
                with file_lock(path.with_name(path.name + ".lock")) if path.name != DB_FILE else contextlib.nullcontext():
                    digest, seq = end()
                    if seq:
                        logregister.record(path, seq, digest)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            continue  # reported when that log is opened


def _set_aside(path: Path, label: str, intact: Callable[[], bool], restart: Callable[[str, int], Any],
               report: dict[str, Any], stamp: str) -> None:
    head = journal.head_path(path)
    try:
        lines = (logregister.recorded(path) or (0, ""))[0]
    except OSError:
        lines = 0  # an unreadable record: the check below fails, and the record is made again
    else:
        if not path.exists() and not head.exists() and not lines:
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    report["checked"].append(label)
    with file_lock(path.with_name(path.name + ".lock")):  # the lock every writer takes
        try:
            if intact():
                return
        except (OSError, ValueError):
            pass  # unreadable counts as damaged
        gone = not path.is_file()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        moved = []
        for source in (path, head):
            if source.exists():
                target = _unused(source, f".quarantined-{stamp}")
                os.replace(source, target)
                moved.append(target.name)
        logregister.forget(path)
        restart(digest, lines if gone else 0)  # under the same lock, so this is the first line of the new log
    report["quarantined"].extend(moved)
    detail = {"file": label, "sha256": digest, "moved": moved}
    report["details"].append({**detail, "deleted_lines": lines} if gone else detail)


def _reason(gone: int, by: str) -> str:
    return f"the log was deleted; restarted by {by}" if gone else f"set aside by {by}"


def _credit(folder: Path) -> dict[str, Any]:
    from .credit import DB_FILE, LAG, Credit

    out: dict[str, Any] = {"user": folder.name}
    if not (folder / DB_FILE).is_file():
        return {**out, "last_good_seq": 0, "intact": False, "problem": "the ledger was deleted",
                "next": "restore a backup; see docs/SECURITY.md"}
    try:
        ledger = Credit(folder)
        intact, out["last_good_seq"] = ledger.verify()
        conn = ledger._connect()
        try:
            problem = ledger._head_problem(conn)
        finally:
            conn.close()
        out["intact"] = bool(intact) and problem in (None, LAG)
    except Exception as exc:  # reported, never touched
        out["intact"], problem = False, type(exc).__name__
    if not out["intact"]:
        out["problem"] = str(problem)
        out["next"] = "python -m mahiki credit verify"
    return out


def quarantine_logs(home: str | Path, key: bytes, by: str) -> dict[str, Any]:
    """Check the auth log, every user's journal and audit log, and the alert sender's audit log."""
    from .backup import pin_home_id

    home = Path(home)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    report: dict[str, Any] = {"checked": [], "quarantined": [], "details": [], "unsigned": [], "credit": []}

    def check_journal(path: Path, label: str) -> None:
        if _needs_signing(path):
            report["unsigned"].append(label)
            return
        _set_aside(path, label, lambda: journal.verify(path, key)[0],
                   lambda digest, gone: journal.start_fresh(path, key, "server", "log_quarantined", digest=digest or None,
                                                            count=gone or None, reason=_reason(gone, by)), report, stamp)

    def check_chain(path: Path, label: str) -> None:
        _set_aside(path, label, lambda: chainlog.verify_log(path)[0],
                   lambda digest, gone: chainlog.ChainLog(path).append_locked(
                       {"event": "log_quarantined", "sha256": digest,  # `digest` is the line's own
                        "deleted_lines": gone, "reason": _reason(gone, by)}), report, stamp)

    pin_home_id(home)  # before the log whose first line gave the id is moved
    check_journal(home / "auth.jsonl", "auth")
    check_chain(home / "notify" / "audit.jsonl", "alerts audit")
    users = home / "users"
    lost = {users / p.relative_to(logregister.normal(users)) for p in logregister.missing(users)}
    folders = {users / p.relative_to(users).parts[0] for p in lost}
    folders |= set(users.iterdir()) if users.is_dir() else set()
    for folder in sorted(folders):  # also a user's folder that was deleted whole
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            continue
        check_journal(folder / "journal.jsonl", f"{folder.name} journal")
        check_chain(folder / "audit.jsonl", f"{folder.name} audit")
        if (folder / "credit.db").exists() or folder / "credit.db" in lost:
            report["credit"].append(_credit(folder))
    if report["unsigned"]:
        report["next"] = "python -m mahiki sign-journals"
    return report


def run_command(home: Path) -> int:
    """`quarantine-auth-log`. Opens no Service, because a Service refuses to start on a damaged log."""
    from .backup import load_key

    report = quarantine_logs(home, load_key(None, create=True), by="owner command line")
    print(json.dumps(report, indent=2))
    if not report["details"]:
        print("Every signed log passed its check: nothing was set aside.")
    return 0
