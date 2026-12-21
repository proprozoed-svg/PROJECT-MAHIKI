"""Build the model stack from environment settings. Local first. Cloud is off unless enabled.

Each specialist role gets its own routed model:
  study -> chat model, then the small fallback
  coder -> code model, then the small fallback
Cloud Claude is appended to both only when MAHIKI_ENABLE_CLOUD=1 and a key is set.
Default model names are the ones chosen in the research; check them with `ollama list`.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

from .adapters import ClaudeAdapter, LocalOpenAIAdapter
from .resilience import RoutedModel

DEFAULTS = {
    "MAHIKI_LOCAL_URL": "http://localhost:11434",
    "MAHIKI_CHAT_MODEL": "qwen3.5:9b",
    "MAHIKI_CODE_MODEL": "qwen2.5-coder:7b",
    "MAHIKI_SMALL_MODEL": "phi4-mini",
}


def build_models(env: Mapping[str, str] | None = None) -> dict[str, RoutedModel]:
    env = os.environ if env is None else env

    def setting(key: str) -> str:
        return env.get(key) or DEFAULTS[key]

    url = setting("MAHIKI_LOCAL_URL")

    def local(model: str) -> LocalOpenAIAdapter:
        return LocalOpenAIAdapter(base_url=url, model=model)

    def stack(primary: str) -> RoutedModel:
        routes = [
            ("local-main", local(primary)),
            ("local-small", local(setting("MAHIKI_SMALL_MODEL"))),
        ]
        if env.get("MAHIKI_ENABLE_CLOUD") == "1" and env.get("ANTHROPIC_API_KEY"):
            routes.append(("cloud", ClaudeAdapter()))
        return RoutedModel(routes)

    return {
        "study": stack(setting("MAHIKI_CHAT_MODEL")),
        "coder": stack(setting("MAHIKI_CODE_MODEL")),
    }
