"""Owner recovery: set damaged logs aside and start fresh signed ones.

A log that does not match its signed head is never extended, so sign-in, chat or tools stop until the owner acts.
Causes: lines were cut or edited, a head file was damaged, or the data was restored without its key folder.

Every log is checked, and only those that fail are touched. A failing log and its head are renamed
<name>.quarantined-<time>, never deleted or overwritten, and the first line of the new log holds the SHA-256 of the
old one. Money is never reset here: each credit ledger is checked and reported, and the owner decides.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from . import chainlog, journal
from .journal import Journal, file_lock


def _unused(path: Path, suffix: str) -> Path:
    candidate, n = path.with_name(path.name + suffix), 1
    while candidate.exists():
        candidate, n = path.with_name(f"{path.name}{suffix}-{n}"), n + 1
    return candidate


def _needs_signing(path: Path) -> bool:
    """A journal from before heads were signed is not damaged: `sign-journals` is the step for it."""
    head = journal.read_head(path)
    return head is not None and "mac" not in head and journal.verify(path)[0]


def _set_aside(path: Path, label: str, intact: Callable[[], bool], restart: Callable[[str], Any],
               report: dict[str, Any], stamp: str) -> None:
    head = journal.head_path(path)
    if not path.exists() and not head.exists():
        return
    report["checked"].append(label)
    with file_lock(path.with_name(path.name + ".lock")):  # the lock every writer takes
        try:
            if intact():
                return
        except (OSError, ValueError):
            pass  # unreadable counts as damaged
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        moved = []
        for source in (path, head):
            if source.exists():
                target = _unused(source, f".quarantined-{stamp}")
                os.replace(source, target)
                moved.append(target.name)
    restart(digest)
    report["quarantined"].extend(moved)
    report["details"].append({"file": label, "sha256": digest, "moved": moved})


def _credit(folder: Path) -> dict[str, Any]:
    from .credit import LAG, Credit

    out: dict[str, Any] = {"user": folder.name}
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
    home = Path(home)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    report: dict[str, Any] = {"checked": [], "quarantined": [], "details": [], "unsigned": [], "credit": []}

    def check_journal(path: Path, label: str) -> None:
        if _needs_signing(path):
            report["unsigned"].append(label)
            return
        _set_aside(path, label, lambda: journal.verify(path, key)[0],
                   lambda digest: Journal(path, key).append("server", "log_quarantined", digest=digest,
                                                            reason=f"set aside by {by}"), report, stamp)

    def check_chain(path: Path, label: str) -> None:
        _set_aside(path, label, lambda: chainlog.verify_log(path)[0],
                   lambda digest: chainlog.ChainLog(path).append({"event": "log_quarantined", "sha256": digest,  # `digest` is the line's own
                                                                  "reason": f"set aside by {by}"}), report, stamp)

    check_journal(home / "auth.jsonl", "auth")
    check_chain(home / "notify" / "audit.jsonl", "alerts audit")
    users = home / "users"
    for folder in sorted(users.iterdir()) if users.is_dir() else []:
        if folder.is_symlink() or not folder.is_dir():
            continue
        check_journal(folder / "journal.jsonl", f"{folder.name} journal")
        check_chain(folder / "audit.jsonl", f"{folder.name} audit")
        if (folder / "credit.db").exists():
            report["credit"].append(_credit(folder))
    if report["unsigned"]:
        report["next"] = "python -m mahiki sign-journals"
    return report


def run_command(home: Path) -> int:
    """`quarantine-auth-log`. Opens no Service, because a Service refuses to start on a damaged log."""
    from .backup import load_key

    report = quarantine_logs(home, load_key(None, create=True), by="owner command line")
    print(json.dumps(report, indent=2))
    if not report["quarantined"]:
        print("Every signed log passed its check: nothing was set aside.")
    return 0
