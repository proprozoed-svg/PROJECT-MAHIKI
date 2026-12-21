"""Build the model stack from environment settings. Local first. Cloud is off unless enabled."""
from __future__ import annotations

import os
from collections.abc import Mapping

from .adapters import ClaudeAdapter, LocalOpenAIAdapter
from .resilience import RoutedModel


def build_model(env: Mapping[str, str] | None = None) -> RoutedModel:
    env = os.environ if env is None else env
    routes = [
        (
            "local",
            LocalOpenAIAdapter(
                base_url=env.get("MAHIKI_LOCAL_URL", "http://localhost:11434"),
                # Exact Qwen tag is not confirmed yet. Set MAHIKI_LOCAL_MODEL to the one you pull.
                model=env.get("MAHIKI_LOCAL_MODEL", "qwen2.5"),
            ),
        )
    ]
    if env.get("MAHIKI_ENABLE_CLOUD") == "1" and env.get("ANTHROPIC_API_KEY"):
        routes.append(("cloud", ClaudeAdapter()))
    return RoutedModel(routes)
