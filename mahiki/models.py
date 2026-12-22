"""Build the model stack from environment settings. Local first. Cloud is off unless enabled.

Each specialist role gets its own routed model:
  study -> chat model, then the small fallback
  coder -> code model, then the small fallback
Cloud Claude is appended to both only when MAHIKI_ENABLE_CLOUD=1 and a key is set.
Default model names are the ones chosen in the research; check them with `ollama list`.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit
from collections.abc import Mapping

from .adapters import ClaudeAdapter, LocalOpenAIAdapter
from .resilience import RoutedModel

DEFAULTS = {
    "MAHIKI_LOCAL_URL": "http://localhost:11434",
    "MAHIKI_CHAT_MODEL": "qwen3.5:9b",
    "MAHIKI_CODE_MODEL": "qwen2.5-coder:7b",
    "MAHIKI_SMALL_MODEL": "phi4-mini",
}


def _is_loopback(host: str) -> bool:
    import ipaddress
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_models(env: Mapping[str, str] | None = None,
                 config: Mapping[str, str] | None = None) -> dict[str, RoutedModel]:
    """config maps a task type (chat, code, small-fast) to a saved model name. An environment
    variable, when set, wins over it, and the saved name wins over the default."""
    from .model_config import TASK_ENV

    env = os.environ if env is None else env
    config = config or {}
    task_of = {var: task for task, var in TASK_ENV.items()}

    def setting(key: str) -> str:
        if env.get(key):
            return env[key]
        if task_of.get(key) in config:
            return config[task_of[key]]
        return DEFAULTS[key]

    url = setting("MAHIKI_LOCAL_URL")
    host = (urlsplit(url).hostname or "")
    if not _is_loopback(host):
        # Chat text must never leave this computer through the local model setting.
        raise ValueError("MAHIKI_LOCAL_URL must point at this computer (localhost or a loopback address)")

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
