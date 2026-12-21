"""Model adapters: one small interface, so a cloud model or a local model can be swapped in."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable, Protocol

from . import remote
from .egress import EgressDenied
from .history import redact
from .remote import RemoteDenied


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


class LocalOpenAIAdapter:
    """A local model server that speaks the OpenAI chat API: Ollama (port 11434) or llama.cpp (8080)."""

    name = "local"

    def __init__(self, base_url: str = "http://localhost:11434", model: str = "qwen2.5", timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def healthy(self, timeout: float = 2.0) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base_url}/v1/models", timeout=timeout) as resp:
                return resp.status == 200
        except Exception:
            return False

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "max_tokens": max_tokens,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=body,
            method="POST",
            headers={"content-type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.load(resp)
            text = data["choices"][0]["message"]["content"]
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"local call failed: {type(exc).__name__}") from None
        if not isinstance(text, str) or not text:
            raise ModelError("local model returned no text")
        return text


class ClaudeAdapter:
    """Claude over the Messages HTTP API. Optional fallback, off by default. Needs ANTHROPIC_API_KEY."""

    name = "claude"
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, model: str | None = None, api_key: str | None = None, timeout: float = 60.0) -> None:
        self.model = model or os.environ.get("MAHIKI_CLOUD_MODEL", "claude-haiku-5-5")
        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        self.timeout = timeout

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        if not self.api_key:
            raise ModelError("ANTHROPIC_API_KEY is not set")
        gate = remote.current()
        if gate is None:
            raise ModelError("cloud route refused: no signed-in user is in scope")
        system, user = redact(system), redact(user)  # secrets in the prompt never leave
        payload = json.dumps(
            {
                "model": self.model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            }
        ).encode("utf-8")
        headers = {
            "content-type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        estimate = (len(system) + len(user)) // 3 + max_tokens  # rough: about 3 characters per token
        try:
            data = gate.call(self.URL, payload, headers, estimate)
        except (EgressDenied, RemoteDenied) as exc:
            raise ModelError(f"cloud route refused: {exc}") from None
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        if not text:
            raise ModelError("claude returned no text")
        return text
