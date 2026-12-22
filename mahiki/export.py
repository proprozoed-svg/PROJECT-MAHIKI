"""Per-user export: one user's memory, conversations, settings and task history, as one zip.

- Only the named user's data. Keys, key hashes, session tokens and other users' rows are never read.
  Background tasks live in one shared database, so they are filtered by owner.
- Built while holding that user's lock, so a write in progress finishes first and the export is
  one moment: its counts in manifest.json match the files in the zip.
- Readable: JSON files plus the user's own journal. The manifest lists every file with its SHA-256,
  the counts, and what is not included.
- Size capped: MAX_EXPORT_BYTES of data before compression. Over the cap, nothing is built.
"""
from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from pathlib import Path
from typing import Any

MAX_EXPORT_BYTES = 128 * 1024 * 1024
EXPORT_VERSION = 1
NOT_INCLUDED = [
    "login keys and key hashes",
    "session tokens",
    "other users' data",
    "sandbox files and skills folder (not part of this export yet)",
    "the server's shared task database rows of other users",
]


class ExportTooLarge(ValueError):
    pass


def _rows(db, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _collect(user_id: str, workspaces, background) -> dict[str, bytes]:
    """Read everything this user owns. Runs under the user's lock, so writes wait for it."""
    files: dict[str, bytes] = {}
    with workspaces.locked(user_id) as ws:
        files["memory.json"] = _json_bytes(_rows(
            ws.memory.db,
            "SELECT id, text, source, sources, author, created, status, confidence FROM memory ORDER BY id",
        ))
        files["memory_history.json"] = _json_bytes(_rows(ws.memory.db, "SELECT * FROM memory_history ORDER BY id"))
        conversations = _rows(
            ws.history.db, "SELECT id, title, created, updated FROM conversations ORDER BY created, id"
        )
        turns = _rows(ws.history.db, "SELECT conv, role, text, created FROM turns ORDER BY seq")
        by_conv: dict[str, list[dict[str, Any]]] = {}
        for turn in turns:
            by_conv.setdefault(turn.pop("conv"), []).append(turn)
        for conv in conversations:
            conv["turns"] = by_conv.get(conv["id"], [])
        files["conversations.json"] = _json_bytes(conversations)
        files["settings.json"] = _json_bytes(ws.settings.get())
        db = ws.core.store.db
        tasks = _rows(db, "SELECT * FROM tasks ORDER BY created, id")
        for task in tasks:
            task["plan"] = _rows(
                db, "SELECT idx, title, state FROM plan_steps WHERE task_id = ? ORDER BY idx", (task["id"],)
            )
        files["tasks.json"] = _json_bytes(tasks)
        audit = ws.folder / "audit.jsonl"
        files["audit.jsonl"] = audit.read_bytes() if audit.is_file() else b""
        files["journal.jsonl"] = ws.journal.path.read_bytes() if ws.journal.path.is_file() else b""

    with background._lock:  # the shared task database: read only this user's rows
        bg = background.db
        bg_tasks = _rows(bg, "SELECT * FROM bg_tasks WHERE owner = ? ORDER BY created, id", (user_id,))
        ids = [t["id"] for t in bg_tasks]
        logs: list[dict[str, Any]] = []
        for task_id in ids:
            logs.extend(_rows(
                bg, "SELECT task_id, seq, ts, event, detail FROM bg_log WHERE task_id = ? ORDER BY seq",
                (task_id,),
            ))
    files["background_tasks.json"] = _json_bytes(
        [{**t, "log": [e for e in logs if e["task_id"] == t["id"]]} for t in bg_tasks]
    )
    return files


def _estimate(user_id: str, workspaces, background) -> int:
    """A cheap size estimate from column lengths and file sizes, taken before any row is read into memory."""
    total = 0
    with workspaces.locked(user_id) as ws:
        for db, sql in (
            (ws.memory.db, "SELECT COALESCE(SUM(LENGTH(text)), 0) FROM memory"),
            (ws.memory.db, "SELECT COALESCE(SUM(LENGTH(old_text)), 0) FROM memory_history"),
            (ws.history.db, "SELECT COALESCE(SUM(LENGTH(text)), 0) FROM turns"),
            (ws.core.store.db, "SELECT COALESCE(SUM(LENGTH(message)), 0) FROM tasks"),
        ):
            total += int(db.execute(sql).fetchone()[0])
        for path in (ws.folder / "audit.jsonl", ws.journal.path):
            total += path.stat().st_size if path.is_file() else 0
    with background._lock:
        total += int(background.db.execute(
            "SELECT COALESCE(SUM(LENGTH(goal) + LENGTH(steps) + LENGTH(detail)), 0) FROM bg_tasks WHERE owner = ?",
            (user_id,),
        ).fetchone()[0])
    return total


def build_user_export(user_id: str, workspaces, background) -> tuple[bytes, dict[str, Any]]:
    """Return (zip bytes, manifest). Refuses before reading rows when the estimate is over the cap."""
    estimate = _estimate(user_id, workspaces, background)
    if estimate > MAX_EXPORT_BYTES:
        raise ExportTooLarge(f"export is too large (about {estimate} bytes; the limit is {MAX_EXPORT_BYTES})")
    files = _collect(user_id, workspaces, background)
    total = sum(len(body) for body in files.values())
    if total > MAX_EXPORT_BYTES:
        raise ExportTooLarge(f"export is too large ({total} bytes; the limit is {MAX_EXPORT_BYTES})")

    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = f"mahiki-export-{stamp}"
    entries = {
        name: {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
        for name, body in files.items()
    }
    manifest = {
        "format": "mahiki-export",
        "version": EXPORT_VERSION,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "counts": {
            "memory_facts": len(json.loads(files["memory.json"])),
            "conversations": len(json.loads(files["conversations.json"])),
            "tasks": len(json.loads(files["tasks.json"])),
            "background_tasks": len(json.loads(files["background_tasks.json"])),
        },
        "files": entries,
        "not_included": NOT_INCLUDED,
        "readme": "Each JSON file is plain text. journal.jsonl is a hash chain: each line stores the hash "
                  "of the line before it. background_tasks.json holds each task with its log.",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{root}/manifest.json", _json_bytes(manifest))
        for name, body in files.items():
            zf.writestr(f"{root}/{name}", body)
    return buf.getvalue(), manifest


def write_export(path: str | Path, data: bytes) -> Path:
    """Write the export. Refuses to overwrite an existing file."""
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"{target} already exists; choose another name")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as fh:
        fh.write(data)
    return target
