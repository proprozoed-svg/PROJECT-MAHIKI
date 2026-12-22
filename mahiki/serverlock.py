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
import time
from pathlib import Path


WAIT_S = 1.0  # a command that only looks (seems_in_use) holds the lock for a moment; a real owner keeps it
LOOK_S = 0.2


class LockHeld(Exception):
    pass


def lock_path(home: str | Path) -> Path:
    home = Path(home)
    return home.parent / f".{home.name}.lock"


def marker_path(home: str | Path) -> Path:
    home = Path(home)
    return home.parent / f".{home.name}.restore-pending"


def inside_lock_path(home: str | Path) -> Path:
    return Path(home) / ".mahiki.lock"


def _lock_soon(path: Path, wait_s: float):
    """_lock until it works, for at most `wait_s`."""
    until = time.monotonic() + wait_s
    while True:
        try:
            return _lock(path)
        except LockHeld:
            if time.monotonic() >= until:
                raise
            time.sleep(0.02)


def _lock(path: Path):
    """An open file holding the lock. OSError when the file cannot be opened, LockHeld when it is taken."""
    fh = open(path, "a+")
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
        raise LockHeld(f"another MAHIKI process is using this data folder (lock: {path.name})") from None
    return fh


def _unlock(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


class DataLock:
    """The lock next to the data folder. A server account often cannot write there (/var/lib/mahiki belongs to it,
    /var/lib does not), so it then holds a lock inside the folder, which every other owner also checks."""

    def __init__(self, home: str | Path) -> None:
        self.home = Path(home)
        self.path = lock_path(home)
        self._fh = None

    def acquire(self, wait_s: float = WAIT_S) -> "DataLock":
        inside = inside_lock_path(self.home)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = _lock_soon(self.path, wait_s)
        except PermissionError:
            self._fh = _lock_soon(inside, wait_s)
            return self
        try:
            if inside.exists():
                _unlock(_lock_soon(inside, wait_s))  # only checked, not held: on Windows an open file would block a restore's move
        except BaseException:
            _unlock(fh)
            raise
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is not None:
            fh, self._fh = self._fh, None
            _unlock(fh)

    def __enter__(self) -> "DataLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def seems_in_use(home: str | Path) -> bool:
    """True when a server or a restore holds this folder, also when it was started under the folder's real path."""
    for folder in {Path(home), Path(home).resolve()}:
        if not lock_path(folder).exists() and not inside_lock_path(folder).exists():
            continue  # never locked, and asking must not leave a file
        try:
            DataLock(folder).acquire(LOOK_S).release()
        except LockHeld:
            return True
        except OSError:
            continue
    return False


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
