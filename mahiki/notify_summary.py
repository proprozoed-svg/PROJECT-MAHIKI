"""The 'what I did' message: short and plain, built from one user's finished background task.

Only these fields are used: goal, state, step counts, the internal reason and the time. Step results
are left out on purpose: they can hold window titles or file text. Anything that looks like a secret,
a long token, a card or phone-like number, or an email is replaced with [hidden]. Other users' data
never reaches this function, because the caller passes one task view that its owner fetched.
Text comes from notify_templates, in the contact's language.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from .notify_templates import state_word, task_extra, text_for

MAX_GOAL = 160
MAX_DETAIL = 80

SECRET_WORD = re.compile(r"(?i)\b(key|token|password|passwd|secret|pin|otp|cvv|card|upi)\b\s*[:=]?\s*\S+")
LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=]{20,}")
NUMBER_LIKE = re.compile(r"\+?\d[\d\s-]{7,}\d")
EMAIL = re.compile(r"\S+@\S+")
# A goal that names any of these is hidden as a whole: "my wifi password is ..." must not reach a message.
CREDENTIAL_WORDS = frozenset({
    "key", "keys", "token", "tokens", "password", "passwords", "passwd", "pwd", "secret", "secrets",
    "pin", "mpin", "otp", "cvv", "cvc", "card", "upi", "passcode", "passphrase", "credential", "credentials",
    "apikey",
})


def names_a_credential(text: str) -> bool:
    """True if any word (split at spaces, underscores, dashes, punctuation) is a credential word."""
    return any(word in CREDENTIAL_WORDS for word in re.split(r"[^a-z0-9]+", text.lower()))


def clean(text: object, limit: int) -> str:
    """One line, printable characters only, secret-looking parts hidden, then capped."""
    # Invisible format characters (zero-width space and the like) go first, so "pass\u200bword" reads as "password".
    visible = "".join(ch for ch in str(text or "") if unicodedata.category(ch) != "Cf")
    value = "".join(ch if ch.isprintable() else " " for ch in visible)
    value = " ".join(value.split())
    if names_a_credential(value):
        return "[hidden]"[:limit]
    for pattern in (SECRET_WORD, LONG_TOKEN, NUMBER_LIKE, EMAIL):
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
