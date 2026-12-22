"""`mahiki init`: first-run helper. Creates the first user, checks Ollama, says what to do next.

Rules:
- The key is printed once, only when a user is created here. Never written to a file or logged.
- Re-running never overwrites anything: if any user exists, no user is created.
- Ollama is only checked (GET /api/tags). Models are never pulled by this command.
"""
from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

from .models import DEFAULTS
from .service import ApiError, Service

MODEL_KEYS = ("MAHIKI_CHAT_MODEL", "MAHIKI_CODE_MODEL", "MAHIKI_SMALL_MODEL")


def _with_tag(name: str) -> str:
    """Ollama lists an untagged model as name:latest. Compare with that tag added."""
    return name if ":" in name else name + ":latest"


def check_ollama(base_url: str, timeout: float = 3.0) -> tuple[bool, set[str]]:
    """Return (running, installed model names). Never raises on a network error."""
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return False, set()
    names = {_with_tag(str(m.get("name", ""))) for m in body.get("models", []) if isinstance(m, dict)}
    return True, names


def wanted_models(env: Mapping[str, str]) -> list[str]:
    seen: list[str] = []
    for key in MODEL_KEYS:
        model = env.get(key) or DEFAULTS[key]
        if model not in seen:
            seen.append(model)
    return seen


def run_init(
    service: Service,
    home: Path,
    env: Mapping[str, str],
    name: str | None = None,
    input_fn: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> int:
    out("MAHIKI first-run check")
    out(f"Data folder: {home}")

    existing = service.users.count()
    if existing:
        out(f"Already set up: {existing} user(s). Nothing was created or changed.")
        out("To add another person: mahiki adduser \"Their Name\"")
        out("To make a new key for someone who lost theirs: mahiki reset-key \"Their Name\"")
    else:
        if not name:
            try:
                name = input_fn("Your name (for sign-in): ").strip()
            except EOFError:
                out('No name given. Run again with: mahiki init --name "Your Name"')
                return 2
        try:
            created = service.create_user(name)
        except ApiError as exc:
            out(exc.message)
            return 1
        out(f"Created user {created['user']['name']}.")
        out("")
        out("YOUR KEY (shown once). Save it now in a password manager or on paper:")
        out(created["key"])
        out("You need the name and this key to sign in to the app.")

    out("")
    base_url = env.get("MAHIKI_LOCAL_URL") or DEFAULTS["MAHIKI_LOCAL_URL"]
    running, installed = check_ollama(base_url)
    if not running:
        out(f"Ollama is not running at {base_url}.")
        out("Open the Ollama app, or run `ollama serve` in a terminal. Then run `mahiki init` again.")
    else:
        missing = [m for m in wanted_models(env) if _with_tag(m) not in installed]
        if not missing:
            out("Ollama is running and all models are installed.")
        else:
            out("Ollama is running. These models are missing. Run each line:")
            for model in missing:
                out(f"  ollama pull {model}")

    out("")
    out("Next steps:")
    out("  Start the server:  mahiki serve        (from source: python -m mahiki serve)")
    out("  Open the app:      Mahiki app          (from source: python -m mahiki_desktop, in the desktop folder)")
    out("  Sign in with your name and key.")
    return 0
