"""Durable task store (SQLite). Core keeps no state in memory, so a crash loses nothing."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .dbcheck import refuse_planted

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

CREATE_PLAN = """
CREATE TABLE IF NOT EXISTS plan_steps (
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    title TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY (task_id, idx)
);
"""

UNFINISHED = ("created", "running", "evaluating")


class TaskStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)  # callers serialize access with a lock
        refuse_planted(self.db, Path(path).name)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA + CREATE_PLAN)

    def _write(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        self.db.execute(sql, args)
        self.db.commit()

    def save_plan(self, task_id: str, titles: list[str]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO plan_steps (task_id, idx, title, state) VALUES (?, ?, ?, 'pending')",
            [(task_id, i, t) for i, t in enumerate(titles)],
        )
        self.db.commit()

    def set_step(self, task_id: str, idx: int, state: str) -> None:
        self._write("UPDATE plan_steps SET state = ? WHERE task_id = ? AND idx = ?", (state, task_id, idx))

    def get_plan(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT idx, title, state FROM plan_steps WHERE task_id = ? ORDER BY idx", (task_id,)
        ).fetchall()
        return [dict(r) for r in rows]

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
