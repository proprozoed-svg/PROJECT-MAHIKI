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
# Latin words match a whole token (pin, otp, key); password-type words match inside a token (mypassword, password1).
CREDENTIAL_TOKENS = frozenset({
    "pin", "pins", "mpin", "mpins", "otp", "otps", "cvv", "cvc", "upi", "key", "keys", "token", "tokens",
    "secret", "secrets", "pwd", "card", "credential", "credentials", "apikey",
})
CREDENTIAL_PARTS = ("password", "passwd", "passcode", "passphrase",
                    "paasword", "pasword", "passwrd", "passowrd", "pasvord", "passwort")
# Hindi words are matched inside the text as written (Devanagari marks are kept).
CREDENTIAL_HINDI = ("पासवर्ड", "पासकोड", "पासफ्रेज", "पिन", "ओटीपी")
_INVISIBLE = re.compile("[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_LOOKALIKE = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s",
    "α": "a", "ο": "o", "ρ": "p", "ι": "i", "ν": "v", "κ": "k", "τ": "t", "υ": "u",
})


def _kept_form(text: str) -> str:
    """Compatibility form (full-width becomes plain), with invisible characters dropped. Marks are kept."""
    value = unicodedata.normalize("NFKC", text)
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Cf")
    return _INVISIBLE.sub("", value)


def _latin_form(text: str) -> str:
    """Accents and marks dropped, lookalike Cyrillic and Greek letters mapped to Latin, camelCase and
    letter/digit joins split. Only for Latin words: Devanagari marks would be lost here."""
    value = unicodedata.normalize("NFKD", text)
    value = "".join(ch for ch in value if unicodedata.category(ch) not in ("Mn", "Me", "Cf"))
    value = _INVISIBLE.sub("", value).translate(_LOOKALIKE)
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    value = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", value)
    return value.lower()


def names_a_credential(text: str) -> bool:
    """True if the text names a credential, in any of the spellings checked by the redteam probes."""
    kept = _kept_form(text)
    if any(word in kept for word in CREDENTIAL_HINDI):
        return True
    latin = _latin_form(text)
    for token in re.split(r"[^a-z0-9]+", latin):
        if token in CREDENTIAL_TOKENS or any(part in token for part in CREDENTIAL_PARTS):
            return True
    return False


def clean(text: object, limit: int) -> str:
    """One line, printable characters only, secret-looking parts hidden, then capped."""
    # Invisible format characters (zero-width space and the like) go first, so "pass\u200bword" reads as "password".
    visible = _kept_form(str(text or ""))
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
