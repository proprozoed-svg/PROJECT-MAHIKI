"""Durable task store (SQLite). Core keeps no state in memory, so a crash loses nothing."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    message TEXT NOT NULL,
    specialist TEXT NOT NULL,
    state TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    task_id TEXT NOT NULL,
    key TEXT NOT NULL,
    payload TEXT NOT NULL,
    created REAL NOT NULL,
    PRIMARY KEY (task_id, key)
);
"""

UNFINISHED = ("created", "running", "evaluating")


class TaskStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def _write(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        self.db.execute(sql, args)
        self.db.commit()

    def create_task(self, task_id: str, trace_id: str, message: str, specialist: str) -> None:
        now = time.time()
        self._write(
            "INSERT INTO tasks (id, trace_id, message, specialist, state, detail, created, updated)"
            " VALUES (?, ?, ?, ?, 'created', '', ?, ?)",
            (task_id, trace_id, message, specialist, now, now),
        )

    def set_state(self, task_id: str, state: str, detail: str = "") -> None:
        self._write(
            "UPDATE tasks SET state = ?, detail = ?, updated = ? WHERE id = ?",
            (state, detail, time.time(), task_id),
        )

    def get(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def unfinished(self) -> list[dict[str, Any]]:
        marks = ",".join("?" * len(UNFINISHED))
        rows = self.db.execute(
            f"SELECT * FROM tasks WHERE state IN ({marks}) ORDER BY created", UNFINISHED
        ).fetchall()
        return [dict(r) for r in rows]

    def has_step(self, task_id: str, key: str) -> bool:
        row = self.db.execute("SELECT 1 FROM steps WHERE task_id = ? AND key = ?", (task_id, key)).fetchone()
        return row is not None

    def record_step(self, task_id: str, key: str, payload: dict[str, Any]) -> None:
        """Record a side effect once. The primary key makes a repeat a no-op."""
        self._write(
            "INSERT OR IGNORE INTO steps (task_id, key, payload, created) VALUES (?, ?, ?, ?)",
            (task_id, key, json.dumps(payload), time.time()),
        )
