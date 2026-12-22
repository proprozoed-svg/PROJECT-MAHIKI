"""Server-wide safe mode. One file in the server's data folder, so it survives restarts.

On: every user is limited to tier-0 tools, and background tasks do not start.
Off: normal rules. A missing file means off. A file that cannot be read or parsed means ON (fail closed).
Changes are journaled by the caller. This module only reads and writes the file."""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable

SAFE_FILE = "safe_mode.json"


def _path(root: str | Path) -> Path:
    return Path(root) / SAFE_FILE


def read(root: str | Path) -> dict[str, Any]:
    """{'engaged': bool, 'changed': float, 'by': str, 'problem': str | None}. Fails closed."""
    path = _path(root)
    try:
        if not path.exists():
            return {"engaged": False, "changed": 0.0, "by": "", "problem": None}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("engaged"), bool):
            raise ValueError("unexpected content")
        return {"engaged": data["engaged"], "changed": float(data.get("changed", 0.0)),
                "by": str(data.get("by", ""))[:64], "problem": None}
    except (OSError, ValueError, TypeError) as exc:
        return {"engaged": True, "changed": 0.0, "by": "", "problem": f"safe_mode.json unreadable ({type(exc).__name__})"}


def engaged(root: str | Path) -> bool:
    return bool(read(root)["engaged"])


def write(root: str | Path, on: bool, by: str, clock: Callable[[], float] = time.time) -> None:
    """Atomic replace, so a crash never leaves a half-written file (which would read as on)."""
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")  # own name: two writers must not take each other's
    tmp.write_text(json.dumps({"engaged": bool(on), "changed": clock(), "by": by[:64]}), encoding="utf-8")
    with open(tmp, "rb+") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp, path)
