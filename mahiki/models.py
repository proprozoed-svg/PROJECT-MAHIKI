"""Build the model stack from environment settings. Local first. Cloud is off unless enabled.

Each specialist role gets its own routed model:
  study -> chat model, then the offline fallback (LFM2.5), then the small model
  coder -> code model, then the small model
The offline fallback takes over chat when the main model is down. Set MAHIKI_FALLBACK_MODEL to
another model id to swap it, or to an empty string to turn it off.
Cloud Claude is appended to both only when MAHIKI_ENABLE_CLOUD=1 and a key is set.
Default model names are the ones chosen in the research; check them with `ollama list`.
"""
from __future__ import annotations

import ipaddress
import os
import urllib.parse
from collections.abc import Mapping

from .adapters import ClaudeAdapter, LocalOpenAIAdapter
from .resilience import RoutedModel

DEFAULTS = {
    "MAHIKI_LOCAL_URL": "http://localhost:11434",
    "MAHIKI_CHAT_MODEL": "qwen3.5:9b",
    "MAHIKI_CODE_MODEL": "qwen2.5-coder:7b",
    "MAHIKI_SMALL_MODEL": "phi4-mini",
    # Liquid LFM2.5 2.6B, Ollama tag LiquidAI/lfm2.5-2.6b. Small enough to run when the main model is down.
    "MAHIKI_FALLBACK_MODEL": "LiquidAI/lfm2.5-2.6b",
}


TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def is_cloud_model(name: str) -> bool:
    """Ollama cloud tags such as gpt-oss:120b-cloud or kimi-k2:cloud run off this computer."""
    n = name.strip().lower()
    return n == "cloud" or n.endswith("-cloud") or n.endswith(":cloud")


def check_local_model(name: str) -> str:
    """Return the model name, or raise ValueError for a cloud-hosted tag. Only local tags may run here."""
    if is_cloud_model(name):
        raise ValueError(
            f"refusing cloud model {name[:60]!r}: it runs on ollama.com, not on this computer. "
            "Pick a local tag, and set OLLAMA_NO_CLOUD=1 in Ollama."
        )
    return name


def check_local_url(url: str, allow_remote: bool = False) -> str:
    """Only this computer, or a private or Tailscale address, unless MAHIKI_ALLOW_REMOTE_LOCAL=1."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("MAHIKI_LOCAL_URL must be an http or https address")
    host = parts.hostname
    if host.lower() == "localhost":
        return url
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None  # a hostname other than localhost needs the explicit switch
    if ip is not None and not ip.is_unspecified and (ip.is_loopback or ip.is_private or ip in TAILSCALE_NET):
        return url
    if allow_remote:
        return url
    raise ValueError(
        "MAHIKI_LOCAL_URL must be this computer, a private network address or a Tailscale address. "
        "Set MAHIKI_ALLOW_REMOTE_LOCAL=1 to allow anything else."
    )


def fallback_model(env: Mapping[str, str]) -> str | None:
    """The offline fallback tag, checked. Empty string turns the fallback off."""
    raw = env.get("MAHIKI_FALLBACK_MODEL", DEFAULTS["MAHIKI_FALLBACK_MODEL"]).strip()
    return check_local_model(raw) if raw else None


def build_models(env: Mapping[str, str] | None = None) -> dict[str, RoutedModel]:
    env = os.environ if env is None else env

    def setting(key: str) -> str:
        return env.get(key) or DEFAULTS[key]

    def model_setting(key: str) -> str:
        return check_local_model(setting(key))

    url = check_local_url(setting("MAHIKI_LOCAL_URL"), env.get("MAHIKI_ALLOW_REMOTE_LOCAL") == "1")

    def local(model: str) -> LocalOpenAIAdapter:
        return LocalOpenAIAdapter(base_url=url, model=model)

    def stack(primary: str, fallback: str | None = None) -> RoutedModel:
        routes = [("local-main", local(primary))]
        if fallback:
            routes.append(("local-fallback", local(fallback)))
        routes.append(("local-small", local(model_setting("MAHIKI_SMALL_MODEL"))))
        if env.get("MAHIKI_ENABLE_CLOUD") == "1" and env.get("ANTHROPIC_API_KEY"):
            routes.append(("cloud", ClaudeAdapter()))
        return RoutedModel(routes)

    return {
        "study": stack(model_setting("MAHIKI_CHAT_MODEL"), fallback_model(env)),
        "coder": stack(model_setting("MAHIKI_CODE_MODEL")),
    }
