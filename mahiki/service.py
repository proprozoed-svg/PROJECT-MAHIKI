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
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .background import BackgroundStore, BackgroundWorker, TaskError, validate_new_task
from .context import ChatSession
from .export import ExportTooLarge, build_user_export
from .desktop import DesktopTools
from .perms import restrict_process, secure_tree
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


EXPORT_GAP_S = 600  # one export per user per 10 minutes


class Service:
    def __init__(self, root: str | Path, models, clock=time.time, desktop_backend=None,
                 desktop_dry_run: bool = True, journal_key: bytes | None = None) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        restrict_process()  # files created from here on are owner-only
        self.models = models
        self._users_lock = threading.Lock()  # accounts and sessions: short, brief holds only
        self._export_lock = threading.Lock()
        self._export_last: dict[str, float] = {}  # user id -> time of the last export attempt (memory only)
        self.export_clock = time.time
        self.users = Users(root / "users.db", clock=clock)
        self.auth_journal = Journal(root / "auth.jsonl", journal_key)
        self.workspaces = Workspaces(root / "users", models, journal_key)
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
            # Kept outside the backup, so a later restore re-applies this reset (see backup.reapply_resets).
            from .backup import record_reset
            record_reset(user.id, user.name, hashlib.sha256(key.encode("utf-8")).hexdigest(), time.time())
            self.auth_journal.append(user.id, "key_reset", reason="admin reset; sessions ended")
            self.workspaces.approvals_for(user.id).revoke_all()
            return {"user": asdict(user), "key": key}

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

    def export_user(self, user: User, key: object, source: str = "local") -> tuple[bytes, dict[str, Any]]:
        """This user's data as one zip. Only this user's rows and files are read; see export.py.

        Needs the user's key again (a step-up, so a stolen session token alone cannot export) and
        allows one export per EXPORT_GAP_S seconds per user."""
        with self._users_lock:
            try:
                self.users.confirm_key(user, key, source)
            except LoginFailed:
                self.auth_journal.append(user.id, "export_refused", reason="key step-up failed")
                raise ApiError(401, "export needs your key again") from None
        now = self.export_clock()
        with self._export_lock:
            last = self._export_last.get(user.id)
            if last is not None and now - last < EXPORT_GAP_S:
                wait = int(EXPORT_GAP_S - (now - last)) + 1
                raise ApiError(429, f"one export per {EXPORT_GAP_S // 60} minutes; try again in {wait} seconds")
            self._export_last[user.id] = now
        try:
            data, manifest = build_user_export(user.id, self.workspaces, self.background)
        except ExportTooLarge as exc:
            raise ApiError(413, str(exc)) from None
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "export_created", reason=f"{len(data)} bytes")
        return data, manifest

    def close(self) -> None:
        self.worker.stop()
        self.background.close()
        self.workspaces.close()
        with self._users_lock:
            self.users.close()
