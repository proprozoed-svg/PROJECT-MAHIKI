"""Pure logic for approval alerts: which approvals are new, and how long to wait between checks.

No Qt here, so it is tested without a window.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .api import Approval

MIN_INTERVAL_MS = 5000  # never check more often than every 5 seconds
MAX_INTERVAL_MS = 60000  # when the server keeps failing, back off to once a minute


@dataclass
class ApprovalWatch:
    """Remembers which approvals were already announced, so each one alerts once."""
    seen: set[int] = field(default_factory=set)

    def new_items(self, pending: list[Approval]) -> list[Approval]:
        fresh = [a for a in pending if a.id not in self.seen]
        self.seen.update(a.id for a in pending)
        self.seen &= {a.id for a in pending}  # forget approvals that are no longer pending
        return fresh

    def reset(self) -> None:
        self.seen.clear()


@dataclass
class Backoff:
    """Polling delay: MIN while things work, doubling on each failure up to MAX."""
    base_ms: int = MIN_INTERVAL_MS
    cap_ms: int = MAX_INTERVAL_MS
    current_ms: int = MIN_INTERVAL_MS

    def __post_init__(self) -> None:
        self.base_ms = max(self.base_ms, MIN_INTERVAL_MS)
        self.current_ms = self.base_ms

    def succeeded(self) -> int:
        self.current_ms = self.base_ms
        return self.current_ms

    def failed(self) -> int:
        self.current_ms = min(self.current_ms * 2, self.cap_ms)
        return self.current_ms

    def reset(self) -> None:
        self.current_ms = self.base_ms


def alert_text(new: list[Approval], limit: int = 160) -> tuple[str, str]:
    """Title and body for a desktop notification. The body carries the exact action, cut to a limit."""
    count = len(new)
    title = "Mahiki needs your approval" if count == 1 else f"Mahiki needs {count} approvals"
    first = new[0].action
    body = first if len(first) <= limit else first[: limit - 1] + "…"
    if count > 1:
        body += f"  (+{count - 1} more in Approvals)"
    return title, body
