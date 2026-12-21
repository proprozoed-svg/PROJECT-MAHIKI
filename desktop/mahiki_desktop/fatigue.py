"""Approval fatigue counter: how many approvals came up today and what happened to each.

Kept on this computer only, in QSettings, and reset each day. It counts what the app saw and what
you pressed; nothing is sent to the server. The app has no edit step for an approval, so an
approval always covers the exact action shown on the card, and "approved without change" equals
"approved" here. The counter says so rather than pretending otherwise.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Callable


@dataclass(frozen=True)
class Today:
    day: str
    asked: int
    approved: int
    denied: int
    expired: int  # the card ran out of time and was denied for no answer


class FatigueCounter:
    def __init__(self, qs, today: Callable[[], str] | None = None) -> None:
        self.qs = qs
        self._today = today or (lambda: date.today().isoformat())
        self._roll()

    def _roll(self) -> None:
        """A new day starts the counts again."""
        day = self._today()
        if str(self.qs.value("fatigue/day", "")) != day:
            self.qs.setValue("fatigue/day", day)
            for key in ("asked", "approved", "denied", "expired"):
                self.qs.setValue(f"fatigue/{key}", 0)
            self.qs.setValue("fatigue/seen", "")
            self.qs.setValue("fatigue/done", "")

    def _ids(self, key: str) -> set[str]:
        raw = str(self.qs.value(f"fatigue/{key}", "") or "")
        return {x for x in raw.split(",") if x}

    def _store_ids(self, key: str, ids: set[str]) -> None:
        self.qs.setValue(f"fatigue/{key}", ",".join(sorted(ids)))

    def _count(self, key: str) -> int:
        try:
            return int(self.qs.value(f"fatigue/{key}", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def saw(self, approval_id: int) -> None:
        """Count an approval once, the first time the app shows it today."""
        self._roll()
        seen = self._ids("seen")
        key = str(approval_id)
        if key not in seen:
            seen.add(key)
            self._store_ids("seen", seen)
            self.qs.setValue("fatigue/asked", self._count("asked") + 1)

    def outcome(self, approval_id: int, kind: str) -> None:
        """kind is approved, denied or expired. Each approval gets one outcome per day."""
        if kind not in ("approved", "denied", "expired"):
            raise ValueError(kind)
        self._roll()
        done = self._ids("done")
        key = str(approval_id)
        if key in done:
            return
        done.add(key)
        self._store_ids("done", done)
        self.qs.setValue(f"fatigue/{kind}", self._count(kind) + 1)

    def today(self) -> Today:
        self._roll()
        return Today(day=str(self.qs.value("fatigue/day", "")), asked=self._count("asked"),
                     approved=self._count("approved"), denied=self._count("denied"),
                     expired=self._count("expired"))


def fatigue_lines(t: Today) -> list[str]:
    decided = t.approved + t.denied + t.expired
    if t.asked == 0:
        return [f"Approvals today ({t.day}): none yet."]
    return [
        f"Approvals today ({t.day}): {t.asked} asked, {decided} answered.",
        f"Approved: {t.approved}. Approved without change: {t.approved} of {decided} answered "
        "(there is no edit step, so every approval is for the exact action shown).",
        f"Denied: {t.denied}. Denied for no answer: {t.expired}.",
    ]
