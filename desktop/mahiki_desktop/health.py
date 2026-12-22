"""Checks the two things Mahiki needs: the Mahiki server and Ollama (the local model runner).

Turns each failure into a plain sentence plus the exact command that fixes it.
Nothing here sends message content anywhere. It only asks "are you running?" and "what is installed?".
"""
from __future__ import annotations

import re

import json
from dataclasses import dataclass, field
from typing import Protocol

from .api import _OPENER  # no environment proxy: the probe must not leak to a proxy either

MAX_PROBE_BYTES = 1_048_576  # a longer reply is cut, fails to parse, and reads as "not running"
SERVER_FIX = "python -m mahiki serve"
OLLAMA_FIX = "ollama serve"

ROLE_LABELS = {"chat": "Chat", "code": "Code", "small": "Small"}


MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")


def pull_command(model: str) -> str:
    """The command is copied to the clipboard, so only a plain model name may go in it. Otherwise: no command."""
    if not MODEL_NAME.fullmatch(model or ""):
        return ""
    return f"ollama pull {model}"


@dataclass(frozen=True)
class OllamaState:
    running: bool
    installed: frozenset[str] = frozenset()


class Probe(Protocol):
    def server_running(self) -> bool: ...
    def ollama(self) -> OllamaState: ...


class HttpProbe:
    """Real checks: GET the server's health route and Ollama's /api/tags list."""

    def __init__(self, server_url: str, ollama_url: str, timeout: float = 2.0) -> None:
        self.server_url = server_url.rstrip("/")
        self.ollama_url = ollama_url.rstrip("/")
        self.timeout = timeout

    def server_running(self) -> bool:
        try:
            with _OPENER.open(self.server_url + "/api/v1/health", timeout=self.timeout) as resp:
                return bool(json.loads(resp.read(MAX_PROBE_BYTES)).get("ok"))
        except (OSError, ValueError, AttributeError):
            return False

    def ollama(self) -> OllamaState:
        try:
            with _OPENER.open(self.ollama_url + "/api/tags", timeout=self.timeout) as resp:
                data = json.loads(resp.read(MAX_PROBE_BYTES))
        except (OSError, ValueError):
            return OllamaState(False)
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return OllamaState(False)
        names = {str(m.get("name", "")) for m in models if isinstance(m, dict)}
        return OllamaState(True, frozenset(n for n in names if n))


@dataclass
class FakeProbe:
    """For tests and mock mode. Set the answers you want to see."""
    server: bool = True
    ollama_running: bool = True
    installed: set[str] = field(default_factory=set)

    def server_running(self) -> bool:
        return self.server

    def ollama(self) -> OllamaState:
        return OllamaState(self.ollama_running, frozenset(self.installed))


def has_model(installed: frozenset[str], name: str) -> bool:
    """'qwen3.5:9b' matches exactly. A name with no tag also matches 'name:latest', as Ollama lists it."""
    return name in installed or (":" not in name and f"{name}:latest" in installed)


@dataclass(frozen=True)
class ModelRow:
    role: str
    name: str
    status: str  # installed | missing | unknown
    command: str  # the pull command when missing, else ""


def model_rows(models: dict[str, str], state: OllamaState) -> list[ModelRow]:
    rows = []
    for role, name in models.items():
        if not state.running:
            rows.append(ModelRow(role, name, "unknown", ""))
        elif has_model(state.installed, name):
            rows.append(ModelRow(role, name, "installed", ""))
        else:
            rows.append(ModelRow(role, name, "missing", pull_command(name)))
    return rows


@dataclass(frozen=True)
class Notice:
    message: str
    command: str = ""


def server_notice() -> Notice:
    return Notice("The Mahiki server is not running. Start it in a terminal, then try again:", SERVER_FIX)


def ollama_notice() -> Notice:
    return Notice("Ollama is not running, so the models cannot answer. Start it in a terminal:", OLLAMA_FIX)


def missing_notice(name: str) -> Notice:
    return Notice(f"The model {name} is not downloaded yet. Download it once in a terminal:", pull_command(name))


def chat_failure_notice(state: OllamaState, models: dict[str, str]) -> Notice:
    if not state.running:
        return ollama_notice()
    for name in models.values():
        if not has_model(state.installed, name):
            return missing_notice(name)
    return Notice("The model did not answer. Check that Ollama is running, then send the message again.")


def health_notice(server_ok: bool, state: OllamaState, models: dict[str, str]) -> Notice | None:
    """What the top banner should say. None means everything is ready."""
    if not server_ok:
        return server_notice()
    if not state.running:
        return ollama_notice()
    for name in models.values():
        if not has_model(state.installed, name):
            return missing_notice(name)
    return None


def connection_report(probe: Probe, server_url: str, ollama_url: str, models: dict[str, str]) -> str:
    """Plain-text result of 'Test connection'. Reads only: nothing is saved or started."""
    lines = []
    if probe.server_running():
        lines.append(f"Mahiki server: reachable at {server_url}.")
    else:
        lines.append(f"Mahiki server: not reachable at {server_url}. On the server computer, start it with: {SERVER_FIX}")
    state = probe.ollama()
    if not state.running:
        lines.append(f"Ollama: not running at {ollama_url}. Start it with: {OLLAMA_FIX}")
        return "\n".join(lines)
    lines.append(f"Ollama: running at {ollama_url}, {len(state.installed)} model(s) installed.")
    for role, name in models.items():
        label = ROLE_LABELS.get(role, role)
        if has_model(state.installed, name):
            lines.append(f"{label} model {name}: installed.")
        else:
            lines.append(f"{label} model {name}: missing. Download it with: {pull_command(name)}")
    return "\n".join(lines)

