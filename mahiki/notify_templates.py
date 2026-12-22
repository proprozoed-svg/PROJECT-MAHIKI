"""Message text in English (en) and Hindi (hi). The language is chosen per contact.

Every text has the same placeholders. Values passed in are already cleaned by notify_summary.clean().
Hindi text is written as a plain, short Devanagari sentence. Have a Hindi speaker check it before the
family relies on it: it is a first draft.
"""
from __future__ import annotations

LANGUAGES = ("en", "hi")

TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "task": "MAHIKI: '{goal}' is {state}. Steps {done} of {total}. {extra}({when} local time)",
        "task_dry": "It was a dry run, so nothing was opened or changed.",
        "task_note": "Note: {detail}. ",
        "test": "MAHIKI test: if you can read or hear this, family alerts work.",
        "approval_needed": "MAHIKI needs your OK before it does one action. Open the app to approve or decline.",
        "kill_switch": "MAHIKI kill switch is on. Background tasks have stopped. Nothing new will run until it is turned off.",
        "security": "MAHIKI blocked repeated suspicious requests to your server. Check the server's audit log.",
        "approval_locked": "MAHIKI stopped taking approvals on your account after several wrong keys. If this was not you, reset your key.",
        "thermal": "MAHIKI: the server computer is too hot. Background work is paused until it cools down.",
        "credit_low": "MAHIKI is running low on service credit. Please top up when you can.",
        "states": {"done": "finished", "failed": "stopped with a problem", "cancelled": "cancelled"},
    },
    "hi": {
        "task": "MAHIKI: '{goal}' {state}. {done} में से {total} चरण पूरे. {extra}({when} स्थानीय समय)",
        "task_dry": "यह ड्राई रन था, इसलिए कुछ खोला या बदला नहीं गया.",
        "task_note": "नोट: {detail}. ",
        "test": "MAHIKI टेस्ट: अगर आप यह पढ़ या सुन सकते हैं, तो परिवार की सूचनाएँ चालू हैं.",
        "approval_needed": "MAHIKI को एक काम से पहले आपकी अनुमति चाहिए. ऐप खोलकर मंज़ूरी दें या मना करें.",
        "kill_switch": "MAHIKI का किल स्विच चालू है. पृष्ठभूमि के काम रुक गए हैं. बंद होने तक कुछ नया नहीं चलेगा.",
        "security": "MAHIKI ने आपके सर्वर पर बार-बार आए संदिग्ध अनुरोध रोके हैं. सर्वर का ऑडिट लॉग देखें.",
        "approval_locked": "MAHIKI ने कई ग़लत कुंजियों के बाद आपके खाते पर मंज़ूरी लेना रोक दिया है. अगर यह आप नहीं थे, तो अपनी कुंजी बदलें.",
        "thermal": "MAHIKI: सर्वर कंप्यूटर बहुत गर्म है. ठंडा होने तक पृष्ठभूमि के काम रुके रहेंगे.",
        "credit_low": "MAHIKI की सेवा का बैलेंस कम हो रहा है. हो सके तो रिचार्ज करें.",
        "states": {"done": "पूरा हो गया", "failed": "किसी समस्या के साथ रुक गया", "cancelled": "रद्द कर दिया गया"},
    },
}


def clean_language(value: object) -> str:
    return value if value in LANGUAGES else "en"


def text_for(lang: str, kind: str, **fields: str) -> str:
    """Render one message. Unknown kind or language falls back to English."""
    table = TEMPLATES[clean_language(lang)]
    if kind == "task":
        fields.setdefault("extra", "")
    template = table.get(kind) or TEMPLATES["en"][kind]
    return template.format(**fields)


def task_extra(lang: str, dry: bool, detail: str) -> str:
    """The optional parts after the step count: dry-run wording and the internal note."""
    table = TEMPLATES[clean_language(lang)]
    out = table["task_dry"] + " " if dry else ""
    if detail:
        out += table["task_note"].format(detail=detail)
    return out


def state_word(lang: str, state: str) -> str | None:
    return TEMPLATES[clean_language(lang)]["states"].get(state)
