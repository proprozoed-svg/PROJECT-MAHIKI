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
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .approvals import approval_scope
from .background import BackgroundStore, BackgroundWorker, TaskError, validate_new_task
from .context import ChatSession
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


class Service:
    def __init__(self, root: str | Path, models, clock=time.time, desktop_backend=None,
                 desktop_dry_run: bool = True, desktop_blocklist=()) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        restrict_process()  # files created from here on are owner-only
        self.models = models
        self._users_lock = threading.Lock()  # accounts and sessions: short, brief holds only
        self.users = Users(root / "users.db", clock=clock)
        self.auth_journal = Journal(root / "auth.jsonl")
        self.workspaces = Workspaces(root / "users", models)
        self.background = BackgroundStore(root / "background.db")
        self.worker = BackgroundWorker(self.background, self.workspaces,
                                       desktop=DesktopTools(desktop_backend, dry_run=desktop_dry_run,
                                                                 blocklist=desktop_blocklist))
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
            self.auth_journal.append(user.id, "key_reset", reason="admin reset; sessions ended")
            self.workspaces.approvals_for(user.id).revoke_all()
            self.background.stop_owner(user.id)  # armed background tasks and their approvals end with the key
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
            # #47: an approval asked in this chat is only usable again in this same conversation (one-offs get
            # a fresh scope, so their approvals can never be reused).
            scope = f"conv:{conversation}" if conversation is not None else f"oneoff:{uuid.uuid4().hex}"
            with approval_scope(scope):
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
        queue = self.workspaces.approvals_for(user.id)
        return [
            {"id": r.id, "task_id": r.task_id, "tool": r.tool, "tier": r.tier, "action": r.action,
             "expires_in": queue.seconds_left(r)}  # no answer by then means denied, and nothing runs
            for r in queue.pending()
        ]

    def _needs_key(self, user: User, request_id: int | None = None, task_id: str | None = None) -> bool:
        """Approving a tier-3 action needs the user's key again, so a stolen session token cannot approve it."""
        from .gateway import RISK_TIER

        if request_id is not None:
            req = next((r for r in self.workspaces.approvals_for(user.id).pending() if r.id == request_id), None)
            return req is not None and req.tier >= 3  # not this user's request: the decision answers 404
        view = self.background.get(user.id, task_id, with_log=False) if task_id else None
        if view is None:
            return False  # not this user's task: the decision is refused the same way as a missing id (404)
        pending = view.get("pending_approval") or {}
        return RISK_TIER.get(pending.get("tool", ""), 3) >= 3

    def decide(self, user: User, request_id: int, approve: bool, key: object = None) -> bool:
        if approve and self._needs_key(user, request_id=request_id) and not self.users.check_key(user.id, key):
            raise ApiError(403, "approving this action needs your key again")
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
        except TaskError as exc:
            raise ApiError(400, str(exc)) from None
        # The journal line is written first. If a crash comes before the task row, the journal shows a task
        # that does not exist (visible, harmless). A task row is never left without its line.
        task_id = uuid.uuid4().hex
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "task_created", task_id=task_id, state="queued")
        try:
            self.background.create(user.id, fields, task_id=task_id)
        except TaskError as exc:
            with self.workspaces.locked(user.id) as ws:
                ws.journal.append(user.id, "task_refused", reason=str(exc)[:80])
            conflict = "kill switch" in str(exc) or "too many" in str(exc)
            raise ApiError(409 if conflict else 400, str(exc)) from None
        return self.background.get(user.id, task_id)

    def list_tasks(self, user: User) -> list[dict[str, Any]]:
        return self.background.list(user.id)

    def get_task(self, user: User, task_id: str) -> dict[str, Any] | None:
        return self.background.get(user.id, task_id)

    def cancel_task(self, user: User, task_id: str) -> bool:
        return self.background.cancel(user.id, task_id)

    def decide_task(self, user: User, task_id: str, approve: bool, key: object = None) -> bool:
        if approve and self._needs_key(user, task_id=task_id) and not self.users.check_key(user.id, key):
            raise ApiError(403, "approving this action needs your key again")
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
        owners = self.background.active_owners() if engaged else []
        cancelled = self.background.set_kill(engaged, by)
        self.auth_journal.append(by[:64], "kill_switch_on" if engaged else "kill_switch_off",
                                 reason=f"{cancelled} tasks cancelled")
        for owner in owners:  # each user's own journal says why their tasks stopped
            self.workspaces.journal_for(owner).append(owner, "kill_switch", reason="kill switch is on")
        return {**self.background.kill_status(), "cancelled": cancelled}

    def close(self) -> None:
        self.worker.stop()
        self.background.close()
        self.workspaces.close()
        with self._users_lock:
            self.users.close()
