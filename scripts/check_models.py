"""Check the local models on your Mac. Run it from the repo root:

    python3 scripts/check_models.py

For each role (study, coder) it checks that the local server is up, then sends one tiny
prompt to the role's main model and to its fallback model. It prints the exact
`ollama pull` command for any model that is not installed.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mahiki.adapters import LocalOpenAIAdapter, ModelError  # noqa: E402
from mahiki.models import build_models  # noqa: E402


def check(role_adapters: Mapping[str, list[LocalOpenAIAdapter]], out: Callable[[str], None] = print) -> int:
    """Return 0 if every model answered, otherwise 1."""
    failures = 0
    server_checked: set[str] = set()
    for role, adapters in role_adapters.items():
        for adapter in adapters:
            if adapter.base_url not in server_checked:
                server_checked.add(adapter.base_url)
                if not adapter.healthy():
                    out(f"FAIL server not reachable at {adapter.base_url}. Start Ollama with: ollama serve")
                    return 1
                out(f"ok   server reachable at {adapter.base_url}")
            start = time.monotonic()
            try:
                reply = adapter.complete("Answer in one word.", "Say: ready", 16)
            except ModelError:
                out(f"FAIL {role}: {adapter.model} did not answer. If it is not installed: ollama pull {adapter.model}")
                failures += 1
                continue
            ms = (time.monotonic() - start) * 1000
            out(f"ok   {role}: {adapter.model} answered in {ms:.0f} ms: {reply[:40]!r}")
    return 1 if failures else 0


def main() -> int:
    models = build_models()
    adapters: dict[str, list[LocalOpenAIAdapter]] = {}
    for role, routed in models.items():
        adapters[role] = [a for name, a, _ in routed.routes if name.startswith("local")]
    return check(adapters)


if __name__ == "__main__":
    sys.exit(main())
