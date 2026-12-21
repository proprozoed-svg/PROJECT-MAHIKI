"""`python -m mahiki desktop doctor`: says what is active and runs a dry-run self-test.

The self-test never opens an app: it forces dry run. It lists windows through the gateway and runs one
dry-run app.open for the first app in desktop.json, then prints the journal line that open wrote. The
journal is a temporary one, so nothing is added to any user's journal.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Callable

from .desktop import DesktopTools, NoBackend
from .gateway import Denied, ToolGateway
from .journal import Journal

PROMPTS = {
    "win": ("Windows: listing titles normally shows no prompt. A program you open may show a SmartScreen "
            "warning or a UAC prompt (opening apps is not built yet). No input or screen-capture prompt."),
    "darwin": ("macOS: lsappinfo lists app names and should show no prompt (checked on a Mac only). Screen "
               "Recording and Accessibility are not requested by this server."),
    "linux": ("Linux X11: no prompt. Wayland sessions show a consent dialog for any portal request, and X11 "
              "tools do not see native Wayland windows."),
}


def _prompt_text() -> str:
    if sys.platform.startswith("win"):
        return PROMPTS["win"]
    if sys.platform == "darwin":
        return PROMPTS["darwin"]
    return PROMPTS["linux"]


def run_doctor(desktop: DesktopTools, reason: str, enabled: bool, out: Callable[[str], None] = print) -> int:
    backend = desktop.backend
    out(f"Platform: {sys.platform}")
    out(f"Backend: {type(backend).__name__}")
    out(f"Enabled: {'yes' if enabled else 'no'} ({reason})")
    out(f"Permission prompts: {_prompt_text()}")
    shells = {"sh", "bash", "zsh", "dash", "fish", "python", "python3", "perl", "ruby", "node", "env",
              "osascript", "powershell", "cmd"}
    for name, argv in sorted(getattr(backend, "apps", {}).items()):
        program = os.path.basename(argv[0]) if argv else ""
        if program in shells:
            out(f"Warning: {name!r} runs {program}, a shell or interpreter. Any argument can run through it.")
    if isinstance(backend, NoBackend) or not enabled:
        out("Self-test: skipped. Desktop control is off. Turn it on in desktop.json to test it.")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        journal = Journal(Path(tmp) / "journal.jsonl")
        scope = frozenset()
        apps = getattr(backend, "apps", {}) or {}
        if apps:
            scope = frozenset(apps)
        forced = DesktopTools(backend, dry_run=True)  # the self-test never opens an app
        handlers = forced.handlers("doctor", journal, scope)
        gateway = ToolGateway(Path(tmp) / "sandbox", handlers=handlers)
        try:
            listed = gateway.call("doctor", "screen.list_windows", {}, frozenset({"screen.list_windows"}))
            titles = listed["windows"]
            out(f"Self-test list: {len(titles)} item(s); first: {json.dumps(titles[:3], ensure_ascii=False)}")
        except Denied as exc:
            out(f"Self-test list: refused ({exc}).")
            return 1
        if apps:
            name = sorted(apps)[0]
            try:
                gateway.call("doctor", "app.open", {"name": name}, frozenset({"app.open"}))
            except Denied as exc:
                out(f"Self-test open: refused ({exc}).")
                return 1
            lines = Path(tmp, "journal.jsonl").read_text(encoding="utf-8").splitlines()
            out(f"Journal line for a dry-run open of {name!r}: {lines[-1]}")
        else:
            out("Self-test open: skipped. No app is mapped in desktop.json.")
    return 0
