"""Rate limits for tool calls, per user. Counters live in the user's folder, so they survive a
restart and are shared by every gateway the user gets (background steps build a new gateway each time).

- Per tool, per minute: DEFAULT_PER_MINUTE, or the tool's own number in PER_TOOL_PER_MINUTE.
- Tier-3 tools (irreversible): TIER3_PER_DAY attempts per UTC day, per tool.
- Remote calls (tier 2, for example net.fetch): REMOTE_PER_DAY per UTC day, for the whole user.

A refused call gets a plain message saying which limit it hit and when it resets. Refused calls
count as attempts, so a loop cannot get around a limit by repeating a refused call.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

DEFAULT_PER_MINUTE = 30
PER_TOOL_PER_MINUTE = {"net.fetch": 6}
TIER3_PER_DAY = 5
REMOTE_PER_DAY = 50
STATE_FILE = "limits.json"
_LOCK = threading.Lock()


class LimitExceeded(PermissionError):
    """A call was refused by a rate limit. The message is safe to show to the user."""


class RateLimits:
    def __init__(self, folder: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(folder) / STATE_FILE
        self.clock = clock

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".limits-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path)

    def admit(self, tool: str, tier: int) -> None:
        """Count one attempt, or raise LimitExceeded with the reason."""
        with _LOCK:
            now = self.clock()
            today = _dt.datetime.fromtimestamp(now, _dt.timezone.utc).strftime("%Y-%m-%d")
            data = self._load()
            day = data.get("day") if isinstance(data.get("day"), dict) else {}
            if day.get("date") != today or not isinstance(day.get("tier3"), dict):
                day = {"date": today, "tier3": {}, "remote": 0}
            minute = data.get("minute") if isinstance(data.get("minute"), dict) else {}
            window = [t for t in minute.get(tool, []) if isinstance(t, (int, float)) and now - t < 60]

            limit = PER_TOOL_PER_MINUTE.get(tool, DEFAULT_PER_MINUTE)
            if len(window) >= limit:
                wait = max(1, math.ceil(60 - (now - min(window))))
                raise LimitExceeded(f"Rate limit: {tool} allows {limit} calls per minute. Try again in {wait}s.")
            if tier == 3:
                used = int(day["tier3"].get(tool, 0))
                if used >= TIER3_PER_DAY:
                    raise LimitExceeded(f"Daily limit: {tool} allows {TIER3_PER_DAY} requests per day. Resets at 00:00 UTC.")
                day["tier3"][tool] = used + 1
            if tier == 2:
                if int(day["remote"]) >= REMOTE_PER_DAY:
                    raise LimitExceeded(f"Daily cap: {REMOTE_PER_DAY} remote calls per day reached. Resets at 00:00 UTC.")
                day["remote"] = int(day["remote"]) + 1

            window.append(now)
            minute = {k: [t for t in v if now - t < 60] for k, v in minute.items() if isinstance(v, list)}
            minute[tool] = window
            self._save({"day": day, "minute": minute})
