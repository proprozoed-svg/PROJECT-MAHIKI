"""Pre-action guardrails. Every user's gateway runs these before approval is even asked.

Each hook returns None to allow, or a reason string to deny. A hook that crashes fails closed.
These two are the only policy hooks in the repo. They block obvious abuse, not every bad plan:
a richer policy needs the owner's rules.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_ARG_CHARS = 4000


def size_limit(task_id: str, tool: str, args: dict[str, Any]) -> str | None:
    for value in args.values():
        if isinstance(value, str) and len(value) > MAX_ARG_CHARS:
            return f"argument over {MAX_ARG_CHARS} characters"
    return None


def no_hidden_paths(task_id: str, tool: str, args: dict[str, Any]) -> str | None:
    path = args.get("path")
    if isinstance(path, str) and any(part.startswith(".") for part in Path(path).parts):
        return "hidden paths are not allowed"
    return None


def default_hooks() -> list:
    return [size_limit, no_hidden_paths]
