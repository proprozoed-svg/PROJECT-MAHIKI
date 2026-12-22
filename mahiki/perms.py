"""Owner-only data. Files are 0600 and folders are 0700 on POSIX systems.

- restrict_process() sets the umask to 077, so files and folders created while the server runs are
  owner-only from the start.
- secure_tree() runs at startup. It fixes any file or folder under the data folder that other users
  can read or write, and reports symlinks (not followed) as warnings.

Windows does not enforce these modes, so secure_tree() only warns there.
"""
from __future__ import annotations

import os
from pathlib import Path

FILE_MODE = 0o600
DIR_MODE = 0o700
WINDOWS_WARNING = "file permissions are not enforced on Windows: keep the data folder private yourself"


def restrict_process() -> None:
    if os.name != "nt":
        os.umask(0o077)


def check_home(root: str | Path) -> None:
    """Refuse a data folder that is not ours to fix. Raises ValueError with the reason.

    Refused: a symlink, the filesystem root, the user's home folder, a folder other accounts can
    write to, and anything under it owned by another account. secure_tree() would otherwise chmod
    other people's files.
    """
    root = Path(root)
    if os.name == "nt":
        return
    if root.is_symlink():
        raise ValueError(f"the data folder {root} is a symbolic link; point MAHIKI_HOME at a real folder")
    real = root.resolve()
    if real == Path(real.anchor) or real == Path.home().resolve():
        raise ValueError(f"the data folder {real} is too broad (the filesystem root or your home folder); "
                         "use a folder of its own, such as ~/mahiki")
    if root.exists():
        st = root.stat()
        if st.st_mode & 0o002 and not st.st_mode & 0o1000:
            raise ValueError(f"the data folder {root} is writable by other accounts; run: chmod 700 {root}")
        uid = os.getuid()
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            for name in dirnames + filenames:
                entry = Path(dirpath) / name
                try:
                    owner = entry.lstat().st_uid
                except OSError:
                    continue
                if owner != uid:
                    raise ValueError(f"{entry} belongs to another account; the data folder must hold only "
                                     "files this server created")


def secure_tree(root: str | Path) -> dict[str, object]:
    """Fix permissions under root. Returns {"fixed": count, "warnings": [...]}."""
    root = Path(root)
    if os.name == "nt":
        return {"fixed": 0, "warnings": [WINDOWS_WARNING]}
    fixed = 0
    warnings: list[str] = []
    root.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        for name in dirnames + filenames:
            if (here / name).is_symlink():
                warnings.append(f"symlink in the data folder was not followed: {name}")
        fixed += _tighten(here, DIR_MODE)
        for name in filenames:
            path = here / name
            if path.is_symlink():
                continue
            fixed += _tighten(path, FILE_MODE)
    return {"fixed": fixed, "warnings": warnings}


def _tighten(path: Path, wanted: int) -> bool:
    """True when the mode was too open and is fixed. A running server makes and removes temporary files all the time, so
    one that is gone by now is no error: a command run beside it must not stop here."""
    try:
        if (path.stat().st_mode & 0o777) & ~wanted == 0:
            return False
        os.chmod(path, wanted)
    except FileNotFoundError:
        return False
    return True
