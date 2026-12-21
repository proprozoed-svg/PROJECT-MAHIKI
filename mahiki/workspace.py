"""Per-user workspace. Each user gets their own folder: memory, conversations, settings, skills,
sandbox, audit log, journal and approval queue. Nothing here is shared between users, except the
model stack, which holds no user data.

Two kinds of state are kept apart:
- UserState (journal, approval queue): small, no open files, kept for the life of the server, so a
  pending approval survives the workspace being closed.
- Workspace (SQLite files and gateway): opened on demand, and at most MAX_OPEN stay open at once.
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .approvals import ApprovalQueue
from .context import ChatSession
from .credit import auto_ok, payment_handler
from .core import Core
from .egress import EgressPolicy
from .gateway import RISK_TIER, ToolGateway
from .limits import RateLimits
from .remote import RemoteGate
from .policy import PolicyEngine
from .guardrails import default_hooks
from .history import History
from .journal import Journal
from .memory import Memory
from .rules import RulesError, validate_rules
from .skills import APPROVALS_FILE, SkillRegistry
from .store import TaskStore

USER_DIR = re.compile(r"[0-9a-f]{32}")
MAX_OPEN = 8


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
    def __init__(self, folder: Path, models, user_id: str, journal: Journal, approvals: ApprovalQueue,
                 server_safe=None) -> None:
        self.folder = folder
        self.user_id = user_id
        self.policy = PolicyEngine(folder, journal, user_id, server_safe=server_safe)
        self.remote_gate = RemoteGate(folder, engine=self.policy, server_safe=server_safe)  # cloud route
        folder.mkdir(parents=True, exist_ok=True)
        self.journal = journal
        self.approvals = approvals
        self.settings = Settings(folder / "settings.json")
        self.gateway = ToolGateway(
            folder / "sandbox",
            audit_path=folder / "audit.jsonl",
            approver=approvals.approver,
            hooks=default_hooks(),
            on_commit=approvals.commit,
            on_release=approvals.release,
            egress=EgressPolicy(folder),
            limits=RateLimits(folder),
            policy=self.policy,
            handlers={"payment.intent": payment_handler(folder)},
            auto_approve=lambda tool, args: auto_ok(folder, tool, args),
        )
        self.memory = Memory(str(folder / "memory.db"))
        self.history = History(folder / "conversations.db")
        self.core = Core(
            TaskStore(folder / "tasks.db"),
            self.gateway,
            models,
            rules=self.settings.get()["rules"],
            session=ChatSession(),
            skills=SkillRegistry(folder / "skills", approvals=folder / APPROVALS_FILE),
            memory=self.memory,
            remote_folder=folder,
            remote_gate=self.remote_gate,
        )
        self.core.recover()  # unfinished tasks from an earlier run are marked interrupted
        from .credit import Credit  # the money check at start: a mismatch freezes spending until the owner clears it
        Credit(folder).startup_check()

    def close(self) -> None:
        self.memory.close()
        self.history.close()
        self.core.store.db.close()


class Workspaces:
    """Per-user state for the life of the server, and per-user workspaces opened on demand.

    Each user has one lock. Work for one user runs under that lock only, so other users are not held up.
    The lock is never held by this class while a model call runs: Core makes the model call inside
    the caller's per-user lock, and no shared lock is held then.
    """

    def __init__(self, root: Path, models) -> None:
        self.root = Path(root)
        self.models = models
        self._lock = threading.Lock()  # guards the dicts below, briefly
        self._user_locks: dict[str, threading.Lock] = {}
        self._file_locks: dict[str, threading.Lock] = {}
        self._state: dict[str, tuple[Journal, ApprovalQueue]] = {}
        self._open: OrderedDict[str, Workspace] = OrderedDict()
        self._user_models: dict[str, object] = {}  # per-user breakers; kept for the life of the server

    @staticmethod
    def _check(user_id: str) -> None:
        if not USER_DIR.fullmatch(user_id):
            raise ValueError("bad user id")  # ids come from the user table, never from a request

    def safe_mode_engaged(self) -> bool:
        from . import safe_mode
        return safe_mode.engaged(self.root)

    def _state_for(self, user_id: str) -> tuple[Journal, ApprovalQueue]:
        if user_id not in self._state:
            journal = Journal(self.root / user_id / "journal.jsonl")
            approvals = ApprovalQueue(
                tiers=dict(RISK_TIER),
                on_event=lambda event, fields: journal.append(user_id, event, **fields),
            )
            self._state[user_id] = (journal, approvals)
        return self._state[user_id]

    def approvals_for(self, user_id: str) -> ApprovalQueue:
        """Approvals need no open workspace, so listing or deciding never opens files."""
        self._check(user_id)
        with self._lock:
            return self._state_for(user_id)[1]

    @contextmanager
    def locked(self, user_id: str) -> Iterator[Workspace]:
        """Hold this user's lock and yield their workspace. Idle workspaces beyond MAX_OPEN are closed."""
        self._check(user_id)
        with self._lock:
            user_lock = self._user_locks.setdefault(user_id, threading.Lock())
        with user_lock:
            yield self._open_ws(user_id)

    def journal_for(self, user_id: str) -> Journal:
        """The user's journal, without opening their workspace."""
        self._check(user_id)
        with self._lock:
            return self._state_for(user_id)[0]

    def file_lock(self, user_id: str) -> threading.Lock:
        """One lock per user for writes and deletes in that user's sandbox. Chat and background steps
        both take it, so they never change the same file at once. It is held only for the moment of a
        write or delete, never for a whole step."""
        self._check(user_id)
        with self._lock:
            return self._file_locks.setdefault(user_id, threading.Lock())

    def _models_for(self, user_id: str):
        """Each user gets their own routed models, with their own breakers (called under self._lock)."""
        if user_id not in self._user_models:
            def own(m):
                return m.fresh() if hasattr(m, "fresh") else m
            if isinstance(self.models, dict):
                self._user_models[user_id] = {k: own(v) for k, v in self.models.items()}
            else:
                self._user_models[user_id] = own(self.models)
        return self._user_models[user_id]

    def _open_ws(self, user_id: str) -> Workspace:
        with self._lock:
            ws = self._open.get(user_id)
            if ws is None:
                journal, approvals = self._state_for(user_id)
                ws = Workspace(self.root / user_id, self._models_for(user_id), user_id, journal, approvals,
                               server_safe=self.safe_mode_engaged)
                ws.gateway.file_lock = self._file_locks.setdefault(user_id, threading.Lock())
                self._open[user_id] = ws
            self._open.move_to_end(user_id)
            for victim in [u for u in self._open if u != user_id]:
                if len(self._open) <= MAX_OPEN:
                    break
                victim_lock = self._user_locks[victim]
                if not victim_lock.acquire(blocking=False):
                    continue  # busy right now: it stays open a little longer
                try:
                    self._open.pop(victim).close()
                finally:
                    victim_lock.release()
            return ws

    def for_user(self, user_id: str) -> Workspace:
        """The user's open workspace. For tests and tools: real calls go through locked()."""
        with self.locked(user_id) as ws:
            return ws

    def open_count(self) -> int:
        with self._lock:
            return len(self._open)

    def close(self) -> None:
        with self._lock:
            for ws in self._open.values():
                ws.close()
            self._open.clear()
