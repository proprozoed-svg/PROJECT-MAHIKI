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
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from . import approvals
from .audit_summary import summarize
from .background import ActionMismatch, BackgroundStore, BackgroundWorker, TaskError, validate_new_task
from .context import ChatSession
from .desktop import DesktopTools
from .perms import restrict_process, secure_tree
from . import policy as policy_module
from .policy import explain as explain_policy
from .history import ConversationLimit
from .journal import Journal, JournalBroken
from .chainlog import ChainBroken
from .status import build_status
from .users import IDLE_TTL_S, LockedOut, LoginFailed, NameTaken, NoSuchUser, User, Users, UserError
from .workspace import SettingsError, Workspaces

MAX_MESSAGE = 4000


PAUSED_MSG = "sign-in is paused: the owner must recover the auth log (see docs/SECURITY.md)"


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _credit_status(folder: Path, user: str) -> dict[str, Any]:
    """Read-only check of one user's credit ledger against its signed head. Money is never reset here: when a
    check fails, the owner decides with the credit command shown."""
    from .credit import LAG, Credit
    try:
        ledger = Credit(folder)
        intact, seq = ledger.verify()
        conn = ledger._connect()
        try:
            problem = ledger._head_problem(conn)
        finally:
            conn.close()
    except Exception as exc:  # unreadable ledger or head: report, do not touch
        return {"user": user, "intact": False, "problem": type(exc).__name__,
                "next": f"python -m mahiki credit verify --user {user}"}
    if problem is not None and problem != LAG:
        intact = False
    out: dict[str, Any] = {"user": user, "intact": bool(intact), "last_good_seq": seq}
    if problem is not None:
        out["problem"] = str(problem)
    if not intact:
        out["next"] = (f"python -m mahiki credit verify --user {user}  (read it, then decide: "
                       f"python -m mahiki credit adopt-head --user {user} only for a ledger that predates heads)")
    return out


def _set_aside_journal(path: Path, label: str, report: dict, by: str, stamp: str) -> str:
    """Check one Journal file; if it fails, set it aside and start a fresh signed log that records the hash."""
    from . import journal as jmod
    if not path.exists() and not jmod.head_path(path).exists():
        return ""
    report["checked"].append(label)
    ok, _ = jmod.verify(path)
    if ok:
        return ""
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    moved = []
    for src in (path, jmod.head_path(path), jmod._pending_path(path)):
        if src.exists():
            dst = _unused_name(src, f".quarantined-{stamp}")
            os.replace(src, dst)
            moved.append(dst.name)
    kp = jmod.key_path(path)
    if kp.exists():
        kp.replace(_unused_name(kp, f".retired-{stamp}"))
    Journal(path).append("server", "log_quarantined", reason=f"{label} set aside by {by[:32]}", digest=digest)
    report["quarantined"].extend(moved)
    report["details"].append({"file": "auth" if label == "auth" else label, "sha256": digest, "moved": moved})
    return digest


def _set_aside_chain(path: Path, label: str, report: dict, by: str, stamp: str) -> None:
    """Same for a ChainLog (the audit log). Its key is shared, so it stays."""
    from . import chainlog as cmod
    if not path.exists() and not cmod._head_path(path).exists():
        return
    report["checked"].append(label)
    ok, _ = cmod.verify_log(path)
    if ok:
        return
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    moved = []
    for src in (path, cmod._head_path(path), cmod._pending_path(path)):
        if src.exists():
            dst = _unused_name(src, f".quarantined-{stamp}")
            os.replace(src, dst)
            moved.append(dst.name)
    cmod.ChainLog(path).append({"event": "log_quarantined", "reason": f"{label} set aside by {by[:32]}",
                                "digest": digest})
    report["quarantined"].extend(moved)
    report["details"].append({"file": label, "sha256": digest, "moved": moved})


def _unused_name(base: Path, suffix: str) -> Path:
    """base + suffix, with a counter if that name is taken, so an earlier copy is never overwritten."""
    candidate = base.with_name(base.name + suffix)
    n = 1
    while candidate.exists():
        candidate = base.with_name(f"{base.name}{suffix}-{n}")
        n += 1
    return candidate


def _anon(raw: object) -> str:
    """A stand-in for a name that failed login: enough to group attempts, never the name itself."""
    return "anon:" + hashlib.sha256(repr(raw).encode("utf-8")).hexdigest()[:12]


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
        self.ban_store = root / "bans.json"  # intrusion bans survive a restart
        # Owner's alert hook for intrusion events: called with (kind, fields). Set by the app or the
        # notify system. None means events are only journaled.
        self.on_alert: Callable[[dict[str, Any]], None] | None = None
        self.workspaces = Workspaces(root / "users", models)
        self.background = BackgroundStore(root / "background.db")
        self.worker = BackgroundWorker(self.background, self.workspaces,
                                       desktop=DesktopTools(desktop_backend, dry_run=desktop_dry_run))
        self.worker.idle_hook = self.run_due_jobs  # the daily credit report runs on idle ticks, once a day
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

    def _auth(self, who: str, event: str, **fields: Any) -> None:
        """Every sign-in record goes through here. A broken auth log answers 503 for right and wrong guesses alike."""
        try:
            self.auth_journal.append(who, event, **fields)
        except (JournalBroken, ChainBroken):
            raise ApiError(503, PAUSED_MSG) from None

    def login(self, name: object, key: object, source: str = "local") -> dict[str, Any]:
        with self._users_lock:
            try:
                token, user = self.users.login(name, key, source)
            except LockedOut:
                self._auth(_anon(name), "login_locked", reason="too many attempts")
                raise ApiError(429, "too many attempts; wait and try again") from None
            except LoginFailed:
                self._auth(_anon(name), "login_failed", reason="wrong name or key")
                raise ApiError(401, "wrong name or key") from None
            self._auth(user.id, "login_ok")
            return {"token": token, "expires_in": IDLE_TTL_S, "user": asdict(user)}

    def logout(self, token: str | None) -> None:
        with self._users_lock:
            user = self.users.verify(token) if token else None
            if user is None:
                raise ApiError(401, "log in first")
            self.users.logout(token)
            self._auth(user.id, "logout")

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

    def step_up(self, user: User, key: object) -> None:
        """Approving needs the user's key again, even with a live session, so a stolen session token alone
        approves nothing. Five wrong keys lock approvals for 15 minutes; logins still work."""
        with self._users_lock:
            try:
                ok = self.users.check_key(user.id, key)
            except LockedOut:
                raise ApiError(429, "approvals are locked for 15 minutes after wrong keys; logins still work") from None
        if not ok:
            self.auth_journal.append(user.id, "approval_key_wrong", reason="approval needs the key again")
            raise ApiError(403, "approving an action needs your key again")

    def decide(self, user: User, request_id: int, approve: bool, action_hash: str | None = None) -> bool:
        """Approving needs the hash of the exact action the owner was shown. A changed action approves nothing."""
        queue = self.workspaces.approvals_for(user.id)
        if approve:
            shown = next((r for r in queue.pending() if r.id == request_id), None)
            if shown is None:
                return False
            if action_hash != approvals.action_hash(shown.action):
                raise ApiError(409, "the action changed or the hash was not sent; nothing was approved")
        return queue.decide(request_id, approve)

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

    def decide_task(self, user: User, task_id: str, approve: bool, action_hash: str | None = None) -> bool:
        """The hash is compared inside the store, under its lock, so the action cannot change between check and yes."""
        if approve:
            view = self.background.get(user.id, task_id, with_log=False)
            if view is None or view.get("state") != "needs_approval":
                return False  # not yours, not waiting: nothing to approve
            if action_hash is None:
                raise ApiError(409, "the action changed or the hash was not sent; nothing was approved")
        try:
            return self.background.decide(user.id, task_id, approve, expected_hash=action_hash if approve else None)
        except ActionMismatch:
            raise ApiError(409, "the action changed or the hash was not sent; nothing was approved") from None

    def stop_my_tasks(self, user: User) -> int:
        """Cancel this user's active tasks only. Other users' tasks are not touched."""
        stopped = self.background.stop_owner(user.id)
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "tasks_stopped", count=stopped)
        return stopped

    def kill_status(self) -> dict[str, Any]:
        return self.background.kill_status()

    def audit_summary(self, user: User) -> dict[str, Any]:
        """This user's own summary. Reads only their folder and their own background tasks."""
        with self.workspaces.locked(user.id) as ws:  # serialises with this user's writers
            folder = ws.folder
            background = self.background.approval_events(user.id)
        summary = summarize(folder, background)
        summary["safe_mode"] = self.safe_mode_status()["engaged"]
        from .credit import Credit
        view = Credit(folder).view(recent=0)
        summary["credit"] = {"balance_paise": view["balance_paise"], "chain_ok": view["chain_ok"]}
        return summary

    def credit_view(self, user: User) -> dict[str, Any]:
        """This user's own credit: balance, rules, recent entries. Read-only; reads only their folder."""
        from .credit import Credit
        with self.workspaces.locked(user.id) as ws:
            return Credit(ws.folder).view()

    def run_due_jobs(self) -> dict[str, Any]:
        """Scheduled work the idle loop runs: the daily credit job, once per UTC day."""
        from .daily import run_daily
        users = [(u.id, self.workspaces.root / u.id) for u in self.users.all()]
        return run_daily(self.workspaces.root, users)

    def safe_mode_status(self) -> dict[str, Any]:
        from . import safe_mode
        return safe_mode.read(self.workspaces.root)

    def safe_mode_set(self, on: bool, by: str) -> dict[str, Any]:
        """Server-wide safe mode: tier 0 only for every user, background tasks paused. Survives restarts.
        Owner command line only. Journaled in the auth journal."""
        from . import safe_mode
        safe_mode.write(self.workspaces.root, on, by)
        self.auth_journal.append(by[:64], "safe_mode_on" if on else "safe_mode_off")
        return self.safe_mode_status()

    def policy_view(self, user: User) -> dict[str, Any]:
        """This user's own policy in plain words. Read-only; reads only their folder. An invalid file
        is reported with its reason and no rules, so nothing is shown as allowed by mistake."""
        with self.workspaces.locked(user.id) as ws:
            policy, error = policy_module.load(ws.folder)
            present = (ws.folder / policy_module.POLICY_FILE).exists()
        if error is not None:
            return {"state": "invalid", "rules": [], "problem": error}
        if policy is None or not present:
            return {"state": "none", "rules": explain_policy(policy_module.Policy()), "problem": None}
        return {"state": "ok", "rules": explain_policy(policy), "problem": None}

    def kill_set_global(self, engaged: bool, by: str) -> dict[str, Any]:
        """The global switch. Reached only from the local command line or with the admin key.
        On: every active task on the server is cancelled and new tasks are refused."""
        cancelled = self.background.set_kill(engaged, by)
        self.auth_journal.append(by[:64], "kill_switch_on" if engaged else "kill_switch_off",
                                 reason=f"{cancelled} tasks cancelled")
        return {**self.background.kill_status(), "cancelled": cancelled}

    def quarantine_auth_log(self, by: str = "admin key") -> dict[str, Any]:
        """Owner recovery after a real tamper event or a moved or restored data folder.

        Checks the auth log, every user's journal and every user's audit log. Only the ones that fail are set
        aside (log, head and pending head, renamed, never deleted or overwritten). Each one's SHA-256 goes into
        the new log's first record. A journal's key is retired; the audit key is shared and stays. Credit ledgers
        are reported, never reset: money needs the owner's own command. Callers check the admin key, or run this
        from the server's own command line."""
        from . import journal as jmod
        from . import chainlog as cmod
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        report: dict[str, Any] = {"checked": [], "quarantined": [], "details": [], "credit": []}
        with self._users_lock:
            auth_digest = _set_aside_journal(self.auth_journal.path, "auth", report, by, stamp)
            users_dir = self.auth_journal.path.parent / "users"
            for folder in sorted(users_dir.iterdir()) if users_dir.is_dir() else []:
                if not folder.is_dir():
                    continue
                _set_aside_journal(folder / "journal.jsonl", f"{folder.name} journal", report, by, stamp)
                _set_aside_chain(folder / "audit.jsonl", f"{folder.name} audit", report, by, stamp)
                if (folder / "credit.db").exists() or (folder / "credit.head.json").exists():
                    report["credit"].append(_credit_status(folder, folder.name))
            if not report["quarantined"]:
                report["note"] = "nothing failed its check; no log was set aside"
        report["sha256"] = auth_digest
        report["fresh_log"] = any(d["file"] == "auth" for d in report["details"])
        self.security_event("log_quarantined", {"address": "server",
                                                "reason": f"{len(report['quarantined'])} log(s) set aside"})
        return report

    def security_event(self, kind: str, fields: dict[str, Any]) -> None:
        """Intrusion defence events (bans, unbans). Journaled to auth.jsonl, then sent to the owner's
        alert hook. A failing hook is journaled and never changes an answer to a request."""
        address = str(fields.get("address", ""))[:64]
        self.auth_journal.append("server", "security_" + kind, address=address,
                                 reason=str(fields.get("reason", ""))[:120],
                                 seconds=fields.get("seconds", 0), strikes=fields.get("strikes", 0))
        hook = self.on_alert
        if hook is None:
            return
        try:
            hook({"kind": kind, "address": address, **{k: v for k, v in fields.items() if k != "address"}})
        except Exception:
            self.auth_journal.append("server", "security_alert_failed", address=address)

    def close(self) -> None:
        self.worker.stop()
        self.background.close()
        self.workspaces.close()
        with self._users_lock:
            self.users.close()
