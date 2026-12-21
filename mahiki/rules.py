"""Project rules: one short file, loaded at the start of every session and put first in every prompt.

Kept under 200 lines so it stays cheap and easy to read. Missing file means no rules.
"""
from __future__ import annotations

from pathlib import Path

MAX_RULE_LINES = 200
DEFAULT_RULES_PATH = Path.home() / ".mahiki" / "RULES.md"


class RulesError(ValueError):
    pass


def load_rules(path: str | Path = DEFAULT_RULES_PATH) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    text = p.read_text(encoding="utf-8").strip()
    lines = text.count("\n") + 1 if text else 0
    if lines > MAX_RULE_LINES:
        raise RulesError(f"{p} has {lines} lines; the limit is {MAX_RULE_LINES}")
    return text


MAX_RULE_CHARS = 16_000


def validate_rules(text: str) -> str:
    """Check rules text from a request or settings file. Returns it trimmed."""
    text = text.strip()
    if len(text) > MAX_RULE_CHARS:
        raise RulesError(f"rules are over {MAX_RULE_CHARS} characters")
    lines = text.count("\n") + 1 if text else 0
    if lines > MAX_RULE_LINES:
        raise RulesError(f"rules have {lines} lines; the limit is {MAX_RULE_LINES}")
    return text
