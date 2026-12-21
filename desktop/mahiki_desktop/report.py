"""'Report a problem' text. Pure Python, no GUI. It never includes keys, tokens, chat content or user names."""
from __future__ import annotations

import re

MAX_STATUS_LINES = 50
MAX_LINE = 200
KEY_SHAPE = re.compile(r"k_[A-Za-z0-9_-]{6,}")  # the shape of a login key from `python -m mahiki adduser`
REMOVED = "[removed]"


def scrub(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Removes anything shaped like a key, and any secret the app holds, then caps the length."""
    out = KEY_SHAPE.sub(REMOVED, text)
    for secret in secrets:
        if secret:
            out = out.replace(secret, REMOVED)
    return out[:MAX_LINE]


def build_report(*, app_version: str, python_version: str, platform_text: str, qt_version: str,
                 server_url: str, server_api: str, status_lines: list[str],
                 secrets: list[str] | tuple[str, ...] = (), server_version: str | None = None) -> str:
    lines = [
        "Mahiki problem report",
        f"App version: {app_version}",
        f"Python: {python_version}",
        f"OS: {platform_text}",
        f"Qt: {qt_version}",
        f"Server address: {scrub(server_url, secrets)}",
        f"Server version: {scrub(server_version, secrets)}" if server_version
        else "Server version: not reported by GET /status",
        f"Server API: {scrub(server_api, secrets)}",
        "",
        f"Last {MAX_STATUS_LINES} status lines (newest last):",
    ]
    recent = [line for line in status_lines if line][-MAX_STATUS_LINES:]
    lines += [scrub(line, secrets) for line in recent] or ["(none)"]
    return "\n".join(lines)
