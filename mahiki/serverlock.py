"""One owner for a data folder at a time: a running server or a restore.

- The lock file sits NEXT TO the data folder (not inside it), so a restore that moves the folder
  does not move the lock out from under the process holding it.
- A restore leaves a marker before it moves anything. `serve` refuses to start while a marker is
  there, so a crash between the two renames is never silently replaced by an empty install.
- POSIX uses flock; Windows uses msvcrt.locking. A lock held by another process is LockHeld.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


class LockHeld(Exception):
    pass


def lock_path(home: str | Path) -> Path:
    home = Path(home)
    return home.parent / f".{home.name}.lock"


def marker_path(home: str | Path) -> Path:
    home = Path(home)
    return home.parent / f".{home.name}.restore-pending"


class DataLock:
    def __init__(self, home: str | Path) -> None:
        self.path = lock_path(home)
        self._fh = None

    def acquire(self) -> "DataLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise LockHeld(f"another MAHIKI process is using this data folder (lock: {self.path.name})") from None
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "DataLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def write_marker(home: str | Path, aside: str) -> None:
    marker_path(home).write_text(json.dumps({"home": str(home), "aside": aside}), encoding="utf-8")


def clear_marker(home: str | Path) -> None:
    marker_path(home).unlink(missing_ok=True)


def startup_problem(home: str | Path) -> str | None:
    """Why `serve` must not start on this folder, or None."""
    marker = marker_path(home)
    if marker.is_file():
        return (f"a restore did not finish ({marker.name} is still there). Check {home} and the folder named "
                f"in the marker before starting. Nothing was started.")
    return None
