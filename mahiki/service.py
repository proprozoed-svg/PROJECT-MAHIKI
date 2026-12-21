"""The service: every API call goes through here. Each method takes the acting user first,
and only touches that user's workspace. Ids of another user's data look like ids that do not exist.
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .users import TOKEN_TTL_S, LoginFailed, NameTaken, User, Users, UserError
from .workspace import SettingsError, Workspaces

MAX_MESSAGE = 4000


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Service:
    def __init__(self, root: str | Path, models, clock=time.time) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()  # one lock: Core and SQLite are used one call at a time
        self.users = Users(root / "users.db", clock=clock)
        self.workspaces = Workspaces(root / "users", models)

    def _ws(self, user: User):
        return self.workspaces.for_user(user.id)

    # --- users -----------------------------------------------------------

    def create_user(self, name: object) -> dict[str, Any]:
        with self.lock:
            try:
                user, key = self.users.create(name)
            except NameTaken as exc:
                raise ApiError(409, str(exc)) from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            return {"user": asdict(user), "key": key}

    def login(self, name: object, key: object) -> dict[str, Any]:
        with self.lock:
            try:
                token, user = self.users.login(name, key)
            except LoginFailed:
                raise ApiError(401, "wrong name or key") from None
            return {"token": token, "expires_in": TOKEN_TTL_S, "user": asdict(user)}

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        with self.lock:
            return self.users.verify(token)

    # --- chat, plan -----------------------------------------------------

    def chat(self, user: User, message: object) -> dict[str, Any]:
        if not isinstance(message, str) or len(message) > MAX_MESSAGE:
            raise ApiError(400, f"message must be text up to {MAX_MESSAGE} characters")
        with self.lock:
            return asdict(self._ws(user).core.handle(message))

    def plan(self, user: User, task_id: str) -> list[dict[str, Any]] | None:
        with self.lock:
            store = self._ws(user).core.store
            if store.get(task_id) is None:
                return None
            return store.get_plan(task_id)

    # --- memory ---------------------------------------------------------

    def facts(self, user: User) -> list[dict[str, Any]]:
        with self.lock:
            return [
                {"id": e.id, "text": e.text, "source": e.source}
                for e in self._ws(user).memory.accepted_all()
            ]

    def forget(self, user: User, entry_id: int) -> bool:
        with self.lock:
            return self._ws(user).memory.forget(entry_id)

    # --- approvals ------------------------------------------------------

    def approvals(self, user: User) -> list[dict[str, Any]]:
        with self.lock:
            return [
                {"id": r.id, "task_id": r.task_id, "tool": r.tool, "tier": r.tier, "action": r.action}
                for r in self._ws(user).approvals.pending()
            ]

    def decide(self, user: User, request_id: int, approve: bool) -> bool:
        with self.lock:
            return self._ws(user).approvals.decide(request_id, approve)

    # --- settings -------------------------------------------------------

    def get_settings(self, user: User) -> dict[str, Any]:
        with self.lock:
            return self._ws(user).settings.get()

    def put_settings(self, user: User, patch: object) -> dict[str, Any]:
        with self.lock:
            ws = self._ws(user)
            try:
                saved = ws.settings.update(patch)
            except SettingsError as exc:
                raise ApiError(400, str(exc)) from None
            ws.core.rules = saved["rules"]  # takes effect on the next message
            return saved

    def close(self) -> None:
        with self.lock:
            self.workspaces.close()
            self.users.close()
