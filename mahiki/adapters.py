"""Model adapters: one small interface, so a cloud model or a local model can be swapped in."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable, Protocol


class ModelError(RuntimeError):
    """A model call failed. The message never contains keys or prompts."""


class ModelAdapter(Protocol):
    name: str

    def complete(self, system: str, user: str, max_tokens: int) -> str: ...


class ScriptedModel:
    """Offline model for tests and dry runs. The responder plays the model."""

    name = "scripted"

    def __init__(self, responder: Callable[[str, str], str]) -> None:
        self.responder = responder

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        return self.responder(system, user)


class ClaudeAdapter:
    """Claude over the Messages HTTP API. Needs ANTHROPIC_API_KEY. Not exercised by tests yet."""

    name = "claude"
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, model: str | None = None, api_key: str | None = None, timeout: float = 60.0) -> None:
        self.model = model or os.environ.get("MAHIKI_CLOUD_MODEL", "claude-haiku-5-5")
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        self.timeout = timeout

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        if not self.api_key:
            raise ModelError("ANTHROPIC_API_KEY is not set")
        body = json.dumps(
            {
                "model": self.model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.URL,
            data=body,
            method="POST",
            headers={
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.load(resp)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ModelError(f"claude call failed: {type(exc).__name__}") from None
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        if not text:
            raise ModelError("claude returned no text")
        return text
