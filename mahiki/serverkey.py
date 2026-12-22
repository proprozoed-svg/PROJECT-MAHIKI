"""Server secrets kept in the OS config folder, never in a user's data folder.

key_path(name, env_var): the file for a named key. The environment variable, when set, names the file instead.
load_key(name, env_var, create): the 32-byte key. Created with mode 0600 when create is True.
Used for the audit head key and the credit ledger head key.
"""
from __future__ import annotations

import os
import secrets
import sys
import tempfile
from pathlib import Path


def key_path(name: str, env_var: str) -> Path:
    given = os.environ.get(env_var)
    if given:
        return Path(given)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "mahiki" / name


def load_key(name: str, env_var: str, create: bool = False) -> bytes:
    """Read the key. Raises OSError when it is missing and create is False (fail closed)."""
    path = key_path(name, env_var)
    if path.is_file():
        return bytes.fromhex(path.read_text(encoding="utf-8").strip())
    if not create:
        raise OSError(f"key file missing: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written in full to its own temporary file, then published only if no key exists yet. Two processes that
    # start together therefore agree on one key; replacing it would leave the other's signatures unverifiable.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_bytes(32).hex())
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass  # another process was first: use its key
        except OSError:  # a filesystem without hard links
            if not path.is_file():
                os.replace(tmp, path)
                tmp = None
    finally:
        if tmp is not None:
            os.unlink(tmp)
    return bytes.fromhex(path.read_text(encoding="utf-8").strip())
