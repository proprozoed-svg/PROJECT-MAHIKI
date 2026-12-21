"""The 'what I did' message: short and plain, built from one user's finished background task.

Only these fields are used: goal, state, step counts, the internal reason and the time. Step results
are left out on purpose: they can hold window titles or file text. Anything that looks like a secret,
a long token, a card or phone-like number, or an email is replaced with [hidden]. Other users' data
never reaches this function, because the caller passes one task view that its owner fetched.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

MAX_GOAL = 160
MAX_DETAIL = 80
STATE_TEXT = {"done": "finished", "failed": "stopped with a problem", "cancelled": "cancelled"}

SECRET_WORD = re.compile(r"(?i)\b(key|token|password|passwd|secret|pin|otp|cvv|card|upi)\b\s*[:=]?\s*\S+")
LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=]{20,}")
NUMBER_LIKE = re.compile(r"\+?\d[\d\s-]{7,}\d")
EMAIL = re.compile(r"\S+@\S+")


def clean(text: object, limit: int) -> str:
    """One line, printable characters only, secret-looking parts hidden, then capped."""
    value = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    value = " ".join(value.split())
    for pattern in (SECRET_WORD, LONG_TOKEN, NUMBER_LIKE, EMAIL):
        value = pattern.sub("[hidden]", value)
    return value[:limit]


def summary_for(view: dict, offset_min: int) -> str | None:
    """Return the message for a finished task, or None if the task is not finished (no message then)."""
    state = view.get("state")
    if state not in STATE_TEXT:
        return None
    goal = clean(view.get("goal"), MAX_GOAL) or "background task"
    done = int(view.get("steps_done") or 0)
    total = int(view.get("steps_total") or 0)
    stamp = datetime.fromtimestamp(float(view.get("updated") or 0), timezone.utc)
    stamp = stamp + timedelta(minutes=int(offset_min))
    parts = [f"MAHIKI: '{goal}' is {STATE_TEXT[state]}.", f"Steps {done} of {total}."]
    if view.get("dry_run"):
        parts.append("It was a dry run, so nothing was opened or changed.")
    detail = clean(view.get("detail"), MAX_DETAIL)
    if detail:
        parts.append(f"Note: {detail}.")
    parts.append(f"({stamp:%d %b %H:%M} local time)")
    return " ".join(parts)
