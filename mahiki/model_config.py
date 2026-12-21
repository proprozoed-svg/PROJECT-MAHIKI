"""Which local model each task type uses. Saved in <home>/models.json by `mahiki models set`.

Precedence for each task: the environment variable (if set), then models.json, then the default.
The server reads these at start, so a change takes effect the next time it starts.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Mapping

# task type -> the environment variable that overrides it
TASK_ENV = {
    "chat": "MAHIKI_CHAT_MODEL",
    "code": "MAHIKI_CODE_MODEL",
    "small-fast": "MAHIKI_SMALL_MODEL",
}
DEFAULT_MODELS = {
    "chat": "qwen3.5:9b",
    "code": "qwen2.5-coder:7b",
    "small-fast": "phi4-mini",
}
USED_BY = {
    "chat": "study specialist: main route",
    "code": "coder specialist: main route",
    "small-fast": "fallback route for both specialists",
}
# An Ollama-style name: letters, digits, dot, dash, underscore and slash, then an optional :tag.
# Nothing else, so a saved value cannot carry spaces, quotes, shell characters or path tricks.
MODEL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,31})?")
FILE_NAME = "models.json"


class ModelConfigError(ValueError):
    pass


def valid_model(name: object) -> bool:
    return isinstance(name, str) and MODEL_NAME_RE.fullmatch(name) is not None


def load_config(home: Path) -> dict[str, str]:
    """The saved task models. Empty when nothing was saved. Raises ModelConfigError when the file
    is unreadable or holds an unknown task or an invalid name."""
    path = Path(home) / FILE_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ModelConfigError(f"{FILE_NAME} is unreadable; fix or remove it") from None
    if not isinstance(data, dict):
        raise ModelConfigError(f"{FILE_NAME} must hold an object")
    for task, model in data.items():
        if task not in TASK_ENV:
            raise ModelConfigError(f"{FILE_NAME} has an unknown task type: {task!r}")
        if not valid_model(model):
            raise ModelConfigError(f"{FILE_NAME} has an invalid model name for {task}")
    return dict(data)


def save_model(home: Path, task: str, model: str) -> None:
    """Validate, then write the whole file atomically. Other tasks are kept."""
    if task not in TASK_ENV:
        raise ModelConfigError(f"unknown task type: {task} (use one of: {', '.join(TASK_ENV)})")
    if not valid_model(model):
        raise ModelConfigError("a model name is letters, digits, . _ - / and an optional :tag, "
                               "up to 64 characters, for example qwen3.5:9b")
    current = load_config(home)
    current[task] = model
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    path = home / FILE_NAME
    tmp = path.with_name(FILE_NAME + ".tmp")
    # Created owner-only from the start (not written then chmod'ed), so no other account can read it.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(current, indent=2))
    os.replace(tmp, path)


def describe(env: Mapping[str, str], saved: Mapping[str, str]) -> list[dict[str, str]]:
    """One row per task: the model in use and where it comes from."""
    rows = []
    for task, var in TASK_ENV.items():
        if env.get(var):
            model, source = env[var], f"environment ({var})"
        elif task in saved:
            model, source = saved[task], f"saved ({FILE_NAME})"
        else:
            model, source = DEFAULT_MODELS[task], "default"
        rows.append({"task": task, "model": model, "source": source, "used_by": USED_BY[task]})
    return rows
