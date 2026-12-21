"""The service: every API call goes through here. Each method takes the acting user first,
and only touches that user's workspace. Ids of another user's data look like ids that do not exist.

Locking:
- Accounts and sessions (users.db) share one short lock.
- Each user's work runs under that user's own lock. A slow model call holds only that user's lock.
- Approvals are read and decided without opening the user's files.

Auth events (logins, lockouts, key resets, logouts) go to auth.jsonl. Each user's actions go to
that user's own journal.jsonl. Neither holds message text, keys, tokens or rules.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .background import BackgroundStore, BackgroundWorker, TaskError, validate_new_task
from .context import ChatSession
from .desktop import DesktopTools
from .perms import restrict_process, secure_tree
from .history import ConversationLimit
from .journal import Journal
from .status import build_status
from .admin_key import AdminKeys
from .users import Disabled, IDLE_TTL_S, LockedOut, LoginFailed, NameTaken, NoSuchUser, User, Users, UserError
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


def _clear_readonly(func, path, _exc) -> None:
    """Windows keeps read-only files undeletable. Clear the flag and try once more."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


class Service:
    def __init__(self, root: str | Path, models, clock=time.time, desktop_backend=None,
                 desktop_dry_run: bool = True) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        restrict_process()  # files created from here on are owner-only
        self.models = models
        self._users_lock = threading.Lock()  # accounts and sessions: short, brief holds only
        self.users = Users(root / "users.db", clock=clock)
        self.auth_journal = Journal(root / "auth.jsonl")
        self.workspaces = Workspaces(root / "users", models)
        self.admin_keys = AdminKeys(root)
        self.background = BackgroundStore(root / "background.db")
        self.worker = BackgroundWorker(self.background, self.workspaces,
                                       desktop=DesktopTools(desktop_backend, dry_run=desktop_dry_run))
        # Fix anything another account could read or write, and remember what was fixed for the log.
        self.startup_report = secure_tree(root)
        if self.startup_report["fixed"]:
            self.auth_journal.append("server", "perms_fixed", count=self.startup_report["fixed"])

    # --- users and sessions ----------------------------------------------

    def create_user(self, name: object) -> dict[str, Any]:
        """Called from the local command line, or from the API by an admin with the admin key."""
        with self._users_lock:
            try:
                user, key = self.users.create(name)
            except NameTaken as exc:
                raise ApiError(409, str(exc)) from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self.auth_journal.append(user.id, "user_created")
            return {"user": asdict(user), "key": key}

    def find_user(self, name: object) -> User | None:
        """Used by the local command line only. Login still needs the key."""
        with self._users_lock:
            return self.users.find_by_name(name)

    def login(self, name: object, key: object, source: str = "local") -> dict[str, Any]:
        with self._users_lock:
            try:
                token, user = self.users.login(name, key, source)
            except LockedOut:
                self.auth_journal.append(_anon(name), "login_locked", reason="too many attempts")
                raise ApiError(429, "too many attempts; wait and try again") from None
            except LoginFailed:
                self.auth_journal.append(_anon(name), "login_failed", reason="wrong name or key")
                raise ApiError(401, "wrong name or key") from None
            except Disabled:
                self.auth_journal.append(_anon(name), "login_disabled", reason="account disabled")
                raise ApiError(403, "this account is disabled") from None
            self.auth_journal.append(user.id, "login_ok")
            return {"token": token, "expires_in": IDLE_TTL_S, "user": asdict(user)}

    def logout(self, token: str | None) -> None:
        with self._users_lock:
            user = self.users.verify(token) if token else None
            if user is None:
                raise ApiError(401, "log in first")
            self.users.logout(token)
            self.auth_journal.append(user.id, "logout")

    def reset_key(self, name: object) -> dict[str, Any]:
        """Admin only: called from the local command line, never from the API.

        The reset is stored in the database, so a server running in another process sees it on the
        next request and refuses the old sessions.
        """
        with self._users_lock:
            try:
                user, key = self.users.reset_key(name)
            except NoSuchUser:
                raise ApiError(404, "no such user") from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self.auth_journal.append(user.id, "key_reset", reason="admin reset; sessions ended")
            self.workspaces.approvals_for(user.id).revoke_all()
            return {"user": asdict(user), "key": key}

    def rotate_admin_key(self) -> str:
        """Admin only: called from the local command line. Returns the new key once; the old one
        (stored, or from the admin key file or environment) stops working at once, with no restart."""
        key = self.admin_keys.rotate()
        self.auth_journal.append("server", "admin_key_rotated")
        return key

    # --- user management (admin only: CLI, or the API with the admin key) ----

    def list_users(self) -> list[dict[str, Any]]:
        with self._users_lock:
            return self.users.list_users()

    def set_user_disabled(self, name: object, disabled: bool) -> dict[str, Any]:
        with self._users_lock:
            user = self._find_user(name)
            self.users.set_disabled(user.id, disabled)
            self.auth_journal.append(user.id, "user_disabled" if disabled else "user_enabled")
            return {"user": {"id": user.id, "name": user.name, "disabled": disabled}}

    def delete_user(self, name: object, confirm: object, finish: bool = False) -> dict[str, Any]:
        """Delete a user and every file they have. The caller must type the exact name again as
        `confirm`. Step one disables the account and ends its sessions, so nobody can log in during
        the wipe. Step two removes the folder. Step three removes the account row. If step two fails,
        the account stays in a deleting state, and `finish=True` retries it by name. The journal
        records the deletion and a file count, never the name."""
        with self._users_lock:
            user = self._find_user(name)
            deleting = self.users.is_deleting(user.id)
            if finish and not deleting:
                raise ApiError(409, "this account is not half-deleted; use delete without finish")
            if not finish and deleting:
                raise ApiError(409, "the last delete did not finish; run it again with finish")
            if not isinstance(confirm, str) or confirm != user.name:
                raise ApiError(400, "type the user's exact name to confirm the delete")
            if not deleting:
                self.users.mark_deleting(user.id)
        self.workspaces.forget(user.id)  # waits for any chat already running for them
        folder = self.workspaces.root / user.id
        files = sum(1 for p in folder.rglob("*") if p.is_file()) if folder.exists() else 0
        try:
            if folder.exists():
                shutil.rmtree(folder, onerror=_clear_readonly)
        except OSError:
            self.auth_journal.append("server", "user_delete_incomplete", count=files)
            raise ApiError(500, "some of the user's files could not be deleted; run "
                                "'python -m mahiki delete-user NAME --finish' once they are free") from None
        with self._users_lock:
            self.users.delete_row(user.id, user.name)
        self.auth_journal.append("server", "user_deleted", count=files)
        return {"deleted": True, "files": files}

    def _find_user(self, name: object) -> User:
        try:
            user = self.users.find(name)
        except UserError as exc:
            raise ApiError(400, str(exc)) from None
        if user is None:
            raise ApiError(404, "no such user")
        return user

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        with self._users_lock:
            return self.users.verify(token)

    def status(self) -> dict[str, Any]:
        # No lock: the probe waits on the network, and the breaker reads are plain attribute reads.
        return build_status(self.models)

    # --- chat, plan -----------------------------------------------------

    def chat(self, user: User, message: object, conversation: str | None = None) -> dict[str, Any]:
        if not isinstance(message, str) or len(message) > MAX_MESSAGE:
            raise ApiError(400, f"message must be text up to {MAX_MESSAGE} characters")
        with self.workspaces.locked(user.id) as ws:
            session = ChatSession()  # a message with no conversation is a one-off: nothing is kept
            if conversation is not None:
                if not ws.history.exists(conversation):
                    raise ApiError(404, "no such conversation")
                session = self._session_for(ws, conversation)
            reply = ws.core.handle(message, session=session)  # the model call runs under this user's lock only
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

    def plan(self, user: User, task_id: str) -> list[dict[str, Any]] | None:
        with self.workspaces.locked(user.id) as ws:
            store = ws.core.store
            if store.get(task_id) is None:
                return None
            return store.get_plan(task_id)

    # --- conversations --------------------------------------------------

    def list_conversations(self, user: User) -> list[dict[str, Any]]:
        with self.workspaces.locked(user.id) as ws:
            return ws.history.list()

    def new_conversation(self, user: User) -> dict[str, Any]:
        with self.workspaces.locked(user.id) as ws:
            try:
                cid = ws.history.create()
            except ConversationLimit as exc:
                raise ApiError(409, str(exc)) from None
            ws.journal.append(user.id, "conversation_created", conversation=cid)
            return {"id": cid, "title": "", "turns": 0}

    def get_conversation(self, user: User, cid: str) -> dict[str, Any] | None:
        with self.workspaces.locked(user.id) as ws:
            return ws.history.get(cid)

    def delete_conversation(self, user: User, cid: str) -> bool:
        with self.workspaces.locked(user.id) as ws:
            if not ws.history.delete(cid):
                return False
            ws.journal.append(user.id, "conversation_deleted", conversation=cid)
            return True

    # --- memory ---------------------------------------------------------

    def facts(self, user: User) -> list[dict[str, Any]]:
        with self.workspaces.locked(user.id) as ws:
            return [
                {"id": e.id, "text": e.text, "source": e.source}
                for e in ws.memory.accepted_all()
            ]

    def forget(self, user: User, entry_id: int) -> bool:
        with self.workspaces.locked(user.id) as ws:
            gone = ws.memory.forget(entry_id)
            if gone:
                ws.journal.append(user.id, "memory_forgotten", item=entry_id)
            return gone

    # --- approvals ------------------------------------------------------

    def approvals(self, user: User) -> list[dict[str, Any]]:
        return [
            {"id": r.id, "task_id": r.task_id, "tool": r.tool, "tier": r.tier, "action": r.action}
            for r in self.workspaces.approvals_for(user.id).pending()
        ]

    def decide(self, user: User, request_id: int, approve: bool) -> bool:
        return self.workspaces.approvals_for(user.id).decide(request_id, approve)

    # --- settings -------------------------------------------------------

    def get_settings(self, user: User) -> dict[str, Any]:
        with self.workspaces.locked(user.id) as ws:
            return ws.settings.get()

    def put_settings(self, user: User, patch: object) -> dict[str, Any]:
        with self.workspaces.locked(user.id) as ws:
            try:
                saved = ws.settings.update(patch)
            except SettingsError as exc:
                raise ApiError(400, str(exc)) from None
            ws.core.rules = saved["rules"]  # takes effect on the next message
            ws.journal.append(user.id, "settings_changed", reason="settings updated")
            return saved

    # --- background tasks -----------------------------------------------

    def create_task(self, user: User, body: object) -> dict[str, Any]:
        try:
            fields = validate_new_task(body)
            task_id = self.background.create(user.id, fields)
        except TaskError as exc:
            conflict = "kill switch" in str(exc) or "too many" in str(exc)
            raise ApiError(409 if conflict else 400, str(exc)) from None
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "task_created", task_id=task_id, state="queued")
        return self.background.get(user.id, task_id)

    def list_tasks(self, user: User) -> list[dict[str, Any]]:
        return self.background.list(user.id)

    def get_task(self, user: User, task_id: str) -> dict[str, Any] | None:
        return self.background.get(user.id, task_id)

    def cancel_task(self, user: User, task_id: str) -> bool:
        return self.background.cancel(user.id, task_id)

    def decide_task(self, user: User, task_id: str, approve: bool) -> bool:
        return self.background.decide(user.id, task_id, approve)

    def stop_my_tasks(self, user: User) -> int:
        """Cancel this user's active tasks only. Other users' tasks are not touched."""
        stopped = self.background.stop_owner(user.id)
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "tasks_stopped", count=stopped)
        return stopped

    def kill_status(self) -> dict[str, Any]:
        return self.background.kill_status()

    def kill_set_global(self, engaged: bool, by: str) -> dict[str, Any]:
        """The global switch. Reached only from the local command line or with the admin key.
        On: every active task on the server is cancelled and new tasks are refused."""
        cancelled = self.background.set_kill(engaged, by)
        self.auth_journal.append(by[:64], "kill_switch_on" if engaged else "kill_switch_off",
                                 reason=f"{cancelled} tasks cancelled")
        return {**self.background.kill_status(), "cancelled": cancelled}

    def close(self) -> None:
        self.worker.stop()
        self.background.close()
        self.workspaces.close()
        with self._users_lock:
            self.users.close()
