"""GET /status: what the server can see about itself and its models.

Reports: the server is up, whether Ollama answers, which configured models are installed or
missing (with the exact pull command), and each model route's circuit breaker state.
Never reports keys, environment values, or any user's data.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable

from .adapters import LocalOpenAIAdapter
from .resilience import RoutedModel

PROBE_TIMEOUT_S = 2.0
MAX_TAGS_BYTES = 256_000


def probe_ollama(base_url: str, timeout: float = PROBE_TIMEOUT_S) -> list[str] | None:
    """Installed model names from Ollama's /api/tags. None when Ollama does not answer."""
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read(MAX_TAGS_BYTES))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return []
    return [m["name"] for m in data["models"] if isinstance(m, dict) and isinstance(m.get("name"), str)]


def _installed(name: str, names: list[str]) -> bool:
    return name in names or f"{name}:latest" in names


def build_status(models: Any, probe: Callable[[str], list[str] | None] = probe_ollama) -> dict[str, Any]:
    roles = models if isinstance(models, dict) else {"all": models}
    routes: list[dict[str, Any]] = []
    wanted: dict[str, set[str]] = {}
    base_url: str | None = None
    for role, model in roles.items():
        if not isinstance(model, RoutedModel):
            continue
        for name, adapter, breaker in model.routes:
            entry: dict[str, Any] = {
                "role": role,
                "route": name,
                "circuit": breaker.state,  # closed | open | half_open, as of the last call
                "failures": breaker.failures,
                "last_error": getattr(model, "last_error", {}).get(name),
            }
            if isinstance(adapter, LocalOpenAIAdapter):
                base_url = base_url or adapter.base_url
                entry["model"] = adapter.model
                wanted.setdefault(adapter.model, set()).add(role)
            routes.append(entry)

    installed_names = probe(base_url) if base_url else None
    reachable = installed_names is not None if base_url else None
    model_rows = []
    for name in sorted(wanted):
        installed = _installed(name, installed_names) if installed_names is not None else None
        model_rows.append({
            "name": name,
            "roles": sorted(wanted[name]),
            "installed": installed,
            "pull": None if installed else f"ollama pull {name}",
        })
    return {
        "server": {"up": True, "api": "v1"},
        "ollama": {"url": base_url, "reachable": reachable},
        "models": model_rows,
        "routes": routes,
    }
