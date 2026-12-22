"""Refuses a database that carries code Mahiki did not put there.

A trigger or a view is stored inside the database file and runs on Mahiki's own statements, so someone who could
write the file once could keep changing data long after. Mahiki creates neither, so finding one is always wrong.
"""
from __future__ import annotations

import sqlite3


class PlantedCode(ValueError):
    pass


def refuse_planted(conn: sqlite3.Connection, name: str) -> None:
    """Call right after opening, before any write. """
    found = conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'view') LIMIT 1").fetchone()
    if found is not None:
        raise PlantedCode(f"{name} holds a {found[0]} that Mahiki did not create: refusing to use it. "
                          "Restore a backup from before it appeared")
