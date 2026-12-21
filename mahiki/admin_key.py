"""The admin key, stored as a SHA-256 digest in <root>/admin.json so it can be rotated from the
command line. A running server reads the file on each admin attempt, so a rotation takes effect
at once, with no restart. The key itself is never written to disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path

ADMIN_FILE = "admin.json"
NEVER = b""  # matches no key: used when the stored file cannot be read (fail closed)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


class AdminKeys:
    def __init__(self, root: str | Path) -> None:
        self.path = Path(root) / ADMIN_FILE

    def stored_digest(self) -> bytes | None:
        """The stored digest, None when no key was ever rotated, NEVER when the file is unreadable."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            return NEVER
        try:
            return bytes.fromhex(json.loads(text)["digest"])
        except (ValueError, KeyError, TypeError):
            return NEVER

    def rotate(self) -> str:
        """Make a new admin key. The old key, stored or from the key file, stops working at once."""
        key = "adm_" + secrets.token_urlsafe(32)
        tmp = self.path.with_name(ADMIN_FILE + ".tmp")
        tmp.write_text(json.dumps({"digest": digest(key).hex()}), encoding="utf-8")
        os.replace(tmp, self.path)
        return key


def read_admin_key_file(path: str | Path) -> str:
    """Read the admin key from a file. The file must not be readable by anyone else, and must be
    owned by the user running the server. Raises ValueError with the reason when it is not.

    On Windows the mode and owner cannot be checked with the standard library, so the check is
    skipped there; the caller is told so and must restrict the file with the file's permissions.
    """
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        raise ValueError(f"admin key file not found: {p}") from None
    if os.name == "nt":
        pass  # no mode or owner check here: see docs/SERVER.md
    else:
        if st.st_mode & 0o077:
            raise ValueError(f"admin key file {p} is readable by others; run: chmod 600 {p}")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise ValueError(f"admin key file {p} must be owned by the user running the server")
    try:
        key = p.read_text(encoding="utf-8").strip()
    except OSError:
        raise ValueError(f"cannot read admin key file: {p}") from None
    if not key:
        raise ValueError(f"admin key file {p} is empty")
    return key
