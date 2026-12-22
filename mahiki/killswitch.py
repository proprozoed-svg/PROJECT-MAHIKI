"""The kill switch on its own path: only the task database is opened, nothing else of the server.

`python -m mahiki kill on` uses it first, so a busy server, a damaged log, a bad config file or a lost key cannot keep
the owner from stopping the tasks. Only turning the switch ON is possible here. Turning it off needs a log line, so that
goes through the Service."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from .background import ACTIVE

WAIT_S = 30.0  # how long to keep trying while other processes write


def is_busy(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc))


def engage(path: str | Path, by: str, cancel: bool = False, wait_s: float | None = None) -> int:
    """Turn the switch on; with `cancel`, cancel every active task in the same step. Returns how many were cancelled.
    Raises FileNotFoundError when there is no task database yet, and sqlite3.Error when it did not work."""
    path = Path(path).absolute()
    if not path.is_file():
        raise FileNotFoundError(path)
    until = time.monotonic() + (WAIT_S if wait_s is None else wait_s)
    while True:
        try:
            return _once(path, by, cancel)
        except sqlite3.OperationalError as exc:
            if not is_busy(exc) or time.monotonic() >= until:
                raise
            time.sleep(0.05)


def _once(path: Path, by: str, cancel: bool) -> int:
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5.0, isolation_level=None)
    try:
        if hasattr(db, "setconfig"):  # Python 3.12+: a planted trigger must not undo the stop
            db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        now, stopped = time.time(), 0
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR REPLACE INTO bg_kill (id, engaged, changed, by_whom) VALUES (1, 1, ?, ?)", (now, by[:64]))
        if cancel:
            stopped = db.execute(
                "UPDATE bg_tasks SET state = 'cancelled', in_flight = 0, pending = NULL, detail = 'kill switch is on',"
                f" updated = ? WHERE state IN ({','.join('?' * len(ACTIVE))})", (now, *ACTIVE)).rowcount
        db.execute("COMMIT")
        return stopped
    finally:
        db.close()  # an unfinished transaction is rolled back
