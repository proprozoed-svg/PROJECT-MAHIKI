"""Task templates for the command line: ready-made task bodies, so no JSON is needed.

A template only fills in a task body. It goes through the same validation as any task, and it
still needs an app that the owner mapped in desktop.json. Dry run is on unless --real is given.
"""
from __future__ import annotations

from typing import Any

TEMPLATES: dict[str, dict[str, Any]] = {
    "list-windows": {
        "about": "list the open windows (read-only)",
        "needs_app": False,
    },
    "open-app": {
        "about": "open one app (dry run unless --real)",
        "needs_app": True,
    },
    "open-app-and-list": {
        "about": "open one app, then list the open windows (for example: open my editor and list windows)",
        "needs_app": True,
    },
}


def build_body(template: str, app: str | None = None, real: bool = False) -> dict[str, Any]:
    if template not in TEMPLATES:
        raise KeyError(f"no template named {template!r}")
    if TEMPLATES[template]["needs_app"] and not app:
        raise ValueError(f"template {template!r} needs --app NAME")
    list_step = {"tool": "screen.list_windows", "args": {}}
    open_step = {"tool": "app.open", "args": {"name": app}} if app else None
    if template == "list-windows":
        steps, grants, scope = [list_step], ["screen.list_windows"], []
    elif template == "open-app":
        steps, grants, scope = [open_step], ["app.open"], [app]
    else:
        steps, grants, scope = [open_step, list_step], ["app.open", "screen.list_windows"], [app]
    return {
        "goal": TEMPLATES[template]["about"] if not app else f"{template} {app}",
        "steps": steps,
        "grants": grants,
        "app_scope": scope,
        "dry_run": not real,
        "max_steps": max(10, len(steps)),
    }
