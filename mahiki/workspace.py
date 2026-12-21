"""Per-user workspace. Each user gets their own folder: memory, tasks, settings, skills,
sandbox, audit log and approval queue. No object here is shared between users, except the
model stack, which holds no user data.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .approvals import ApprovalQueue
from .journal import Journal
from .context import ChatSession
from .core import Core
from .gateway import RISK_TIER, ToolGateway
from .history import History
from .memory import Memory
from .rules import RulesError, validate_rules
from .skills import SkillRegistry
from .store import TaskStore

USER_DIR = re.compile(r"[0-9a-f]{32}")


class SettingsError(ValueError):
    pass


class Settings:
    """Per-user settings in one small JSON file. Only the keys in DEFAULTS are accepted."""

    DEFAULTS: dict[str, Any] = {"rules": ""}

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return dict(self.DEFAULTS)
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SettingsError(f"settings file is unreadable: {self.path.name}") from None
        return {**self.DEFAULTS, **{k: v for k, v in stored.items() if k in self.DEFAULTS}}

    def get(self) -> dict[str, Any]:
        return dict(self.data)

    def update(self, patch: object) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise SettingsError("expected an object")
        unknown = sorted(set(patch) - set(self.DEFAULTS))
        if unknown:
            raise SettingsError(f"unknown setting: {unknown[0]}")
        new = dict(self.data)
        if "rules" in patch:
            if not isinstance(patch["rules"], str):
                raise SettingsError("rules must be text")
            try:
                new["rules"] = validate_rules(patch["rules"])
            except RulesError as exc:
                raise SettingsError(str(exc)) from None
        self._save(new)
        self.data = new
        return dict(new)

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.path)  # replaces the old file on every OS


class Workspace:
    def __init__(self, folder: Path, models, user_id: str = "") -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.journal = Journal(folder / "journal.jsonl")  # append-only: who, what, why, approval id
        self.settings = Settings(folder / "settings.json")
        self.approvals = ApprovalQueue(
            tiers=dict(RISK_TIER),
            on_event=lambda event, fields: self.journal.append(user_id, event, **fields),
        )
        self.gateway = ToolGateway(
            folder / "sandbox", audit_path=folder / "audit.jsonl", approver=self.approvals.approver
        )
        self.memory = Memory(str(folder / "memory.db"))
        self.history = History(folder / "conversations.db")
        self.core = Core(
            TaskStore(folder / "tasks.db"),
            self.gateway,
            models,
            rules=self.settings.get()["rules"],
            session=ChatSession(),
            skills=SkillRegistry(folder / "skills"),
            memory=self.memory,
        )
        self.core.recover()  # unfinished tasks from an earlier run are marked interrupted

    def close(self) -> None:
        self.memory.close()
        self.history.close()
        self.core.store.db.close()


class Workspaces:
    """One workspace per user id, created on first use and kept for the life of the server."""

    def __init__(self, root: Path, models) -> None:
        self.root = Path(root)
        self.models = models
        self._items: dict[str, Workspace] = {}

    def for_user(self, user_id: str) -> Workspace:
        if not USER_DIR.fullmatch(user_id):
            raise ValueError("bad user id")  # ids come from the user table, never from a request
        ws = self._items.get(user_id)
        if ws is None:
            ws = Workspace(self.root / user_id, self.models, user_id)
            self._items[user_id] = ws
        return ws

    def close(self) -> None:
        for ws in self._items.values():
            ws.close()
        self._items.clear()
