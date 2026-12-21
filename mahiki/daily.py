"""The daily credit job. Once per UTC day, for every user: reconcile, write the report, run the money check.

It runs from the server's idle loop (BackgroundWorker.idle_hook), not from the task queue, because the task
queue runs owner-requested tasks and has no recurring schedule yet. A marker file per day makes it run once,
even after restarts. Running it again is harmless: it only skips a day that is already marked done."""
from __future__ import annotations

import datetime as dt
import time
from pathlib import Path
from typing import Iterable

from .credit import Credit

MARKER_DIR = "_daily"


def _utc_day(now: float) -> str:
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d")


def run_daily(root: str | Path, users: Iterable[tuple[str, Path]], day: str | None = None,
              now: float | None = None) -> dict:
    root = Path(root)
    day = day or _utc_day(time.time() if now is None else now)
    marker = root / MARKER_DIR / f"{day}.done"
    if marker.exists():
        return {"skipped": True, "day": day}
    ran, frozen = 0, []
    for user_id, folder in users:
        text = Credit(folder).report(day)
        ran += 1
        if "FAILED" in text:
            frozen.append(user_id)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"ran for {ran} users\n", encoding="utf-8")
    return {"skipped": False, "day": day, "ran": ran, "frozen": frozen}
