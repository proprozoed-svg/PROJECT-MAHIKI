"""The service: every API call goes through here. Each method takes the acting user first,
and only touches that user's workspace. Ids of another user's data look like ids that do not exist.

Auth events (logins, lockouts, key resets, logouts) go to auth.jsonl. Each user's actions go to
that user's own journal.jsonl. Neither holds message text, keys, tokens or rules.
"""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .context import ChatSession
from .history import ConversationLimit
from .journal import Journal
from .status import build_status
from .users import IDLE_TTL_S, LockedOut, LoginFailed, NameTaken, NoSuchUser, User, Users, UserError
from .workspace import SettingsError, Workspaces

MAX_MESSAGE = 4000


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _anon(raw: object) -> str:
    """A stand-in for a name that failed login: enough to group attempts, never the name itself."""
    return "anon:" + hashlib.sha256(repr(raw).encode("utf-8")).hexdigest()[:12]


class Service:
    def __init__(self, root: str | Path, models, clock=time.time) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()  # one lock: Core and SQLite are used one call at a time
        self.models = models
        self.users = Users(root / "users.db", clock=clock)
        self.auth_journal = Journal(root / "auth.jsonl")
        self.workspaces = Workspaces(root / "users", models)

    def _ws(self, user: User):
        return self.workspaces.for_user(user.id)

    def status(self) -> dict[str, Any]:
        # No lock: the probe waits on the network, and the breaker reads are plain attribute reads.
        return build_status(self.models)

    # --- users and sessions ----------------------------------------------

    def create_user(self, name: object) -> dict[str, Any]:
        with self.lock:
            try:
                user, key = self.users.create(name)
            except NameTaken as exc:
                raise ApiError(409, str(exc)) from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self.auth_journal.append(user.id, "user_created")
            return {"user": asdict(user), "key": key}

    def login(self, name: object, key: object) -> dict[str, Any]:
        with self.lock:
            try:
                token, user = self.users.login(name, key)
            except LockedOut:
                self.auth_journal.append(_anon(name), "login_locked", reason="too many attempts")
                raise ApiError(429, "too many attempts; wait and try again") from None
            except LoginFailed:
                self.auth_journal.append(_anon(name), "login_failed", reason="wrong name or key")
                raise ApiError(401, "wrong name or key") from None
            self.auth_journal.append(user.id, "login_ok")
            return {"token": token, "expires_in": IDLE_TTL_S, "user": asdict(user)}

    def logout(self, token: str | None) -> None:
        with self.lock:
            user = self.users.verify(token) if token else None
            if user is None:
                raise ApiError(401, "log in first")
            self.users.logout(token)
            self.auth_journal.append(user.id, "logout")

    def reset_key(self, name: object) -> dict[str, Any]:
        """Admin only: called from the local command line, never from the API."""
        with self.lock:
            try:
                user, key = self.users.reset_key(name)
            except NoSuchUser:
                raise ApiError(404, "no such user") from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self.auth_journal.append(user.id, "key_reset", reason="admin reset; sessions ended")
            self._ws(user).approvals.revoke_all()
            return {"user": asdict(user), "key": key}

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        with self.lock:
            return self.users.verify(token)

    # --- chat, plan -----------------------------------------------------

    def chat(self, user: User, message: object, conversation: str | None = None) -> dict[str, Any]:
        if not isinstance(message, str) or len(message) > MAX_MESSAGE:
            raise ApiError(400, f"message must be text up to {MAX_MESSAGE} characters")
        with self.lock:
            ws = self._ws(user)
            session = ChatSession()  # a message with no conversation is a one-off: nothing is kept
            if conversation is not None:
                if not ws.history.exists(conversation):
                    raise ApiError(404, "no such conversation")
                session = self._session_for(ws, conversation)
            reply = ws.core.handle(message, session=session)
            if conversation is not None:
                ws.history.append(conversation, message, reply.text)
            ws.journal.append(
                user.id, "chat", task_id=reply.task_id, state=reply.state,
                specialist=reply.specialist, conversation=conversation,
            )
            return {**asdict(reply), "conversation": conversation}

    @staticmethod
    def _session_for(ws, conversation: str) -> ChatSession:
        """Compacted history rebuilt from stored turns. Nothing is cached, so a delete leaves no summary behind."""
        session = ChatSession()
        for turn in ws.history.recent(conversation):
            session.add(turn.role, turn.text)
        return session

    # --- conversations --------------------------------------------------

    def list_conversations(self, user: User) -> list[dict[str, Any]]:
        with self.lock:
            return self._ws(user).history.list()

    def new_conversation(self, user: User) -> dict[str, Any]:
        with self.lock:
            ws = self._ws(user)
            try:
                cid = ws.history.create()
            except ConversationLimit as exc:
                raise ApiError(409, str(exc)) from None
            ws.journal.append(user.id, "conversation_created", conversation=cid)
            return {"id": cid, "title": "", "turns": 0}

    def get_conversation(self, user: User, cid: str) -> dict[str, Any] | None:
        with self.lock:
            return self._ws(user).history.get(cid)

    def delete_conversation(self, user: User, cid: str) -> bool:
        with self.lock:
            ws = self._ws(user)
            if not ws.history.delete(cid):
                return False
            ws.journal.append(user.id, "conversation_deleted", conversation=cid)
            return True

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
            ws = self._ws(user)
            gone = ws.memory.forget(entry_id)
            if gone:
                ws.journal.append(user.id, "memory_forgotten", item=entry_id)
            return gone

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
            ws.journal.append(user.id, "settings_changed", reason="settings updated")
            return saved

    def close(self) -> None:
        with self.lock:
            self.workspaces.close()
            self.users.close()
