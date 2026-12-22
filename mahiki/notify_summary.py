"""The 'what I did' message: short and plain, built from one user's finished background task.

Only these fields are used: goal, state, step counts, the internal reason and the time. Step results
are left out on purpose: they can hold window titles or file text. Anything that looks like a secret,
a link, a long token, a card or phone-like number, or an email is replaced with [hidden]. Other users' data
never reaches this function, because the caller passes one task view that its owner fetched.
Text comes from notify_templates, in the contact's language.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .notify_templates import state_word, task_extra, text_for

MAX_GOAL = 160
MAX_DETAIL = 80

SECRET_WORD = re.compile(r"(?i)\b(key|token|password|passwd|secret|pin|otp|cvv|card|upi)\b\s*[:=]?\s*\S+")
LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=]{20,}")
NUMBER_LIKE = re.compile(r"\+?\d[\d\s-]{7,}\d")
EMAIL = re.compile(r"\S+@\S+")
# A text from MAHIKI is trusted, so it never carries a link: with a scheme, or any name.tld with an optional path.
# Bare addresses count too: phones turn 192.0.2.7/login into a link.
LINK = re.compile(r"(?i)\[(?=[^\]]*:[^\]]*:)[0-9a-f:.%]+\]\S*|(?<![\w.])\d{1,3}(?:[.\u3002\uff0e\uff61]\d{1,3}){3}(?![\w.]\d)\S*"
                  r"|(?<![\w:])(?=[0-9a-f:]*:[0-9a-f:]*:)[0-9a-f:]*::?[0-9a-f:.]*/\S+|\b0x[0-9a-f]{6,}\S*|\b[a-z][a-z0-9+.-]*:/{1,2}\S*|\b(?:[\w-]+[.\u3002\uff0e\uff61])+[^\W\d_]{2,}(?:[:/?#]\S*)?")


def clean(text: object, limit: int) -> str:
    """One line, printable characters only, secret-looking parts hidden, then capped."""
    value = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    value = " ".join(value.split())
    for pattern in (LINK, SECRET_WORD, LONG_TOKEN, NUMBER_LIKE, EMAIL):
        value = pattern.sub("[hidden]", value)
    return value[:limit]


def summary_for(view: dict, offset_min: int, lang: str = "en") -> str | None:
    """Return the message for a finished task, or None if the task is not finished (no message then)."""
    state = view.get("state")
    word = state_word(lang, state) if state else None
    if word is None:
        return None
    goal = clean(view.get("goal"), MAX_GOAL) or "background task"
    stamp = datetime.fromtimestamp(float(view.get("updated") or 0), timezone.utc)
    stamp = stamp + timedelta(minutes=int(offset_min))
    extra = task_extra(lang, bool(view.get("dry_run")), clean(view.get("detail"), MAX_DETAIL))
    return text_for(lang, "task", goal=goal, state=word, done=int(view.get("steps_done") or 0),
                    total=int(view.get("steps_total") or 0), extra=extra, when=f"{stamp:%d %b %H:%M}")
