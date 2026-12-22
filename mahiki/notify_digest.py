"""Family daily digest: one short message per person, listing that person's own finished tasks in the last 24 hours.

- Only the owner's task views go in. The caller fetches them with the owner's id, so other users' tasks never reach here.
- Goals and state words are cleaned by notify_summary.clean(), so secret-looking text becomes [hidden].
- The text is capped at MAX_DIGEST characters. Items that do not fit are counted as "and N more".
- Building a digest sends nothing. notify_store parks it as 'awaiting_approval' until the recipient approves that exact text.
"""
from __future__ import annotations

from typing import Any

from .notify_summary import clean
from .notify_templates import state_word, text_for

WINDOW_S = 24 * 3600
MAX_DIGEST = 600
MAX_ITEM_GOAL = 60
MORE_RESERVE = 40  # room kept for the "and N more" tail
FINISHED = ("done", "failed", "cancelled")


def finished_in_window(views: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """Finished tasks whose last update is within the last 24 hours, newest first (as the store lists them)."""
    out = []
    for view in views:
        if view.get("state") not in FINISHED:
            continue
        if float(view.get("updated") or 0) < now - WINDOW_S:
            continue
        out.append(view)
    return out


def build_digest(views: list[dict[str, Any]], now: float, lang: str = "en", when: str = "") -> str | None:
    """The digest text for one person, or None when nothing finished in the window (then no message is sent)."""
    done = finished_in_window(views, now)
    if not done:
        return None
    head = text_for(lang, "digest_head", when=when, count=str(len(done)))
    items: list[str] = []
    for view in done:
        item = text_for(
            lang, "digest_item",
            goal=clean(view.get("goal"), MAX_ITEM_GOAL) or "background task",
            state=state_word(lang, str(view.get("state"))) or "",
            done=str(int(view.get("steps_done") or 0)),
            total=str(int(view.get("steps_total") or 0)),
        )
        candidate = head + "; ".join([*items, item]) + "."
        if len(candidate) + MORE_RESERVE > MAX_DIGEST and items:
            break
        items.append(item)
    body = head + "; ".join(items) + "."
    left = len(done) - len(items)
    if left > 0:
        body += " " + text_for(lang, "digest_more", count=str(left))
    return body[:MAX_DIGEST]
