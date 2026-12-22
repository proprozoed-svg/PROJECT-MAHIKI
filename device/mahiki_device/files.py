"""Tier 0 and tier 1 file operations, inside the allowed roots only."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from .gates import MAX_READ_BYTES, MAX_WRITE_BYTES, check_path


class OpError(Exception):
    pass


class FileOps:
    def __init__(self, roots: list[str], state_dir: str):
        self.roots = [os.path.realpath(os.path.expanduser(r)) for r in roots]
        self.state_dir = os.path.realpath(state_dir)
        self.backup_dir = Path(self.state_dir) / "backups"

    def check(self, path: str) -> str:
        """Resolve and gate a path. Raises OpError when it is refused."""
        try:
            return check_path(path, self.roots, self.state_dir)
        except PermissionError as exc:
            raise OpError(str(exc)) from None

    _path = check

    def list_dir(self, path: str, limit: int = 500) -> dict:
        real = self._path(path)
        if not os.path.isdir(real):
            raise OpError("not a folder")
        entries = []
        for entry in sorted(os.scandir(real), key=lambda e: e.name)[:limit]:
            try:
                if entry.name.startswith(".") and entry.name in {".ssh", ".gnupg", ".aws"}:
                    continue
                kind = "dir" if entry.is_dir(follow_symlinks=False) else "file"
                entries.append({"name": entry.name, "type": kind})
            except OSError:
                continue
        return {"path": real, "entries": entries, "truncated": len(entries) >= limit}

    def read_file(self, path: str) -> dict:
        real = self._path(path)
        if not os.path.isfile(real):
            raise OpError("not a file")
        size = os.path.getsize(real)
        if size > MAX_READ_BYTES:
            raise OpError(f"file is {size} bytes; the read limit is {MAX_READ_BYTES}")
        with open(real, "rb") as fh:
            raw = fh.read(MAX_READ_BYTES + 1)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise OpError("binary files are not supported yet") from None
        return {"path": real, "text": text, "bytes": size}

    def write_file(self, path: str, content: str) -> dict:
        if not isinstance(content, str):
            raise OpError("content must be a string")
        data = content.encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise OpError("content is over the 1 MB write limit")
        real = self._path(path)
        if os.path.isdir(real):
            raise OpError("path is a folder")
        backup = self._backup(real)
        parent = os.path.dirname(real)
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".mahiki-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, real)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return {"path": real, "bytes": len(data), "backup": backup}

    def edit_file(self, path: str, old: str, new: str) -> dict:
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise OpError("old must be a non-empty string and new a string")
        current = self.read_file(path)
        count = current["text"].count(old)
        if count != 1:
            raise OpError(f"old text must occur exactly once; found {count}")
        updated = current["text"].replace(old, new, 1)
        result = self.write_file(path, updated)
        result["replaced"] = True
        return result

    def _backup(self, real: str) -> str | None:
        if not os.path.isfile(real):
            return None
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        dest = self.backup_dir / f"{int(time.time() * 1000)}_{Path(real).name}"
        shutil.copy2(real, dest)
        return str(dest)
