"""The admin key, stored as a SHA-256 digest in <root>/admin.json so it can be rotated from the
command line. A running server reads the file on each admin attempt, so a rotation takes effect
at once, with no restart. The key itself is never written to disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
from pathlib import Path

ADMIN_FILE = "admin.json"
ROTATED_MARK = "admin.rotated"  # written on every rotation, kept apart from admin.json
MAX_KEY_FILE_BYTES = 4096
NEVER = b""  # matches no key: used when the stored file cannot be read (fail closed)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


class AdminKeys:
    def __init__(self, root: str | Path) -> None:
        self.path = Path(root) / ADMIN_FILE

    def stored_digest(self) -> bytes | None:
        """The stored digest, None when no key was ever rotated, NEVER when the file is unreadable."""
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            # Deleting admin.json must not revive a retired key: once a rotation happened, a missing
            # file means fail closed, and only a new rotation (or a restore of admin.json) fixes it.
            return NEVER if (self.path.parent / ROTATED_MARK).exists() and not self._unfinished() else None
        except OSError:
            return NEVER
        try:
            return bytes.fromhex(json.loads(raw.decode("utf-8"))["digest"])
        except (ValueError, KeyError, TypeError, AttributeError):  # UnicodeDecodeError is a ValueError
            return NEVER

    @property
    def _next(self) -> Path:
        return self.path.with_name(ADMIN_FILE + ".tmp")

    def _unfinished(self) -> bool:
        """Did the first rotation ever stop before its swap? The mark names the key it was for, and that key is still
        waiting in the temporary file, so nobody was given it and the key from the file or environment still counts.
        A mark that a full disk cut short names the start of that key, or nothing."""
        try:
            waiting = json.loads(self._next.read_text(encoding="utf-8"))["digest"]
            named = (self.path.parent / ROTATED_MARK).read_text(encoding="utf-8").strip()
            return not self.path.exists() and waiting.startswith(named)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def rotate(self) -> str:
        """Make a new admin key. The old key, stored or from the key file, stops working at once. The swap is the last
        step: whatever stops this before it leaves the old key working, and nothing after it can lose the new one."""
        key = "adm_" + secrets.token_urlsafe(32)
        stored, mark = digest(key).hex(), self.path.parent / ROTATED_MARK
        if self._unfinished():
            mark.unlink()
        self._next.write_text(json.dumps({"digest": stored}), encoding="utf-8")
        if not mark.exists():
            mark.write_text(stored + "\n", encoding="utf-8")
        os.replace(self._next, self.path)
        return key


def read_admin_key_file(path: str | Path) -> str:
    """Read the admin key from a file. The file must not be readable by anyone else, and must be
    owned by the user running the server. Raises ValueError with the reason when it is not.

    On Windows the mode and owner cannot be checked with the standard library, so the check is
    skipped there; the caller is told so and must restrict the file with the file's permissions.
    """
    p = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)  # a FIFO must not hang us
    try:
        fd = os.open(p, flags)
    except OSError:
        raise ValueError(f"admin key file not found or not openable: {p}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"admin key file {p} must be a plain file (not a link, pipe or folder)")
        if os.name != "nt":  # no mode or owner check on Windows: see docs/SERVER.md
            if st.st_mode & 0o077:
                raise ValueError(f"admin key file {p} is readable by others; run: chmod 600 {p}")
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise ValueError(f"admin key file {p} must be owned by the user running the server")
        if st.st_size > MAX_KEY_FILE_BYTES:
            raise ValueError(f"admin key file {p} is too large to be a key")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(MAX_KEY_FILE_BYTES + 1)
    except ValueError:
        raise
    except OSError:
        raise ValueError(f"cannot read admin key file: {p}") from None
    finally:
        os.close(fd)
    try:
        key = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError(f"admin key file {p} is not text") from None
    if not key.isprintable():
        raise ValueError(f"admin key file {p} has control characters")
    if not key:
        raise ValueError(f"admin key file {p} is empty")
    return key
