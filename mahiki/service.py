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

import contextlib
import hashlib
import os
import shutil
import sqlite3
import stat
import sys
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterator

from .approvals import ActionChanged, HashRequired, approval_scope, no_answer_seconds
from .audit_summary import summarize
from . import logregister
from .backup import home_id, record_change, settle_home
from .background import ApprovalExpired, BackgroundStore, BackgroundWorker, TaskError, validate_new_task
from . import policy as policy_module
from .policy import explain as explain_policy
from .context import ChatSession
from .notify import ConfigError as NotifyConfigError
from .notify_store import NotifyService
from .export import ExportTooLarge, build_user_export
from .desktop import DesktopTools
from .devices import (DEFAULT_MAX_DEVICES, MAX_DEVICES_CEILING, SAVE_EVERY_S, DeviceError, DeviceLimit,
                      DeviceSlots, DeviceStore, valid_device_name)
from .perms import check_home, restrict_process, secure_tree
from .history import ConversationLimit
from .journal import Journal, JournalError
from .memory import UNSURE_ENV, classify, load_unsure_below
from .recovery import record_logs
from .resilience import RoutedModel
from .status import build_status
from .admin_key import AdminKeys
from .thermal import ModelGate, ThermalConfig, ThermalController
from .thermal_sensors import SensorHub
from .users import Disabled, IDLE_TTL_S, LockedOut, LoginFailed, NameTaken, NoSuchUser, User, Users, UserError
from .workspace import SettingsError, UserGone, Workspaces

MAX_MESSAGE = 4000
CREDENTIAL_NOTE = "[a password or key was here; it was not kept]"
LOUD_EVENTS = frozenset({"banned", "unbanned", "entry_locked", "entry_spike", "log_quarantined"})  # own line limit
AUTH_LINES_PER_MINUTE = 30  # failed logins and lockouts written to auth.jsonl per minute; the rest are counted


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


EXPORT_GAP_S = 600  # one export per user per 10 minutes


class Service:
    def __init__(self, root: str | Path, models, clock=time.time, desktop_backend=None,
                 desktop_dry_run: bool = True, desktop_blocklist=(), journal_key: bytes | None = None,
                 thermal_config: ThermalConfig | None = None, thermal_hub: SensorHub | None = None) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        restrict_process()  # files created from here on are owner-only
        self.models = models
        self._clock = clock
        self._fail_lock = threading.Lock()
        self._fail_window = [0.0, 0, 0]  # window start, lines written this window, lines suppressed
        self._users_lock = threading.Lock()  # accounts and sessions: short, brief holds only
        self._export_lock = threading.Lock()
        self._export_last: dict[str, float] = {}  # user id -> time of the last export attempt (memory only)
        self.export_clock = time.time
        self.users = Users(root / "users.db", clock=clock)
        self._event_window = [0.0, 0, 0]  # the same for security events, so failed logins cannot crowd them out
        if journal_key is not None:
            settle_home(root)  # first: a folder that was moved brings the records of its logs along
        self.auth_journal = Journal(root / "auth.jsonl", journal_key)
        if journal_key is not None:
            record_logs(root)
        approval_ttl = no_answer_seconds()  # MAHIKI_APPROVAL_NO_ANSWER_S, or five minutes
        load_unsure_below(os.environ.get(UNSURE_ENV))  # a bad value is refused at start, not at a user's first message
        self.workspaces = Workspaces(root / "users", models, approval_ttl=approval_ttl, home=root,
                                     journal_key=journal_key)
        self.admin_keys = AdminKeys(root)
        self._home = root
        # The urgent-alert hook, on_urgent(owner_id, kind, key): set to the notifier below. A hook error never
        # reaches a request.
        self.on_urgent: Callable[[str, str, str], None] | None = None
        self.ban_store = root / "bans.json"  # intrusion bans survive a restart
        # The owner's alert hook for intrusion events: called with one dict. None means journal only.
        self.on_alert: Callable[[dict[str, Any]], None] | None = None
        self.devices = DeviceStore(self.users.db)  # device keys, in the users database
        # Live slots. Wall-clock time, so the saved last-seen times stay comparable across restarts.
        self.slots = DeviceSlots(DEFAULT_MAX_DEVICES, clock=time.time)
        self.slots.restore(self.devices.recently_seen(time.time() - IDLE_TTL_S))  # survive a restart
        self._device_tokens: dict[str, list[str]] = {}  # device id -> session tokens started from it
        self._device_saved: dict[str, float] = {}  # device id -> when last-seen was last written
        self._alerted_locks: dict[str, str] = {}  # user id -> lock key already alerted
        self.background = BackgroundStore(root / "background.db", approval_ttl=approval_ttl)
        # Thermal limiter. Off unless a config is given (the server gives one; tests do not touch hardware).
        self.thermal = ThermalController(thermal_config or ThermalConfig(enabled=False),
                                         thermal_hub or SensorHub([]), on_change=self._thermal_changed,
                                         on_critical=self._thermal_critical)
        # Family alerts. Off until notify.json turns them on; every message goes through its own egress check.
        self.notify = NotifyService(root, self.background, clock=clock, resolve_user=self._user_id_by_name)
        self.notify.on_pause = self._alerts_paused
        self.notify.on_undelivered = self._alerts_undelivered
        self.background.on_finish = self.notify.on_task_finished  # a task ended: summary text
        self.on_urgent = self.background.on_urgent = self.notify.on_urgent_event
        self.workspaces.on_low = self.notify.enqueue  # low credit balance, once a day
        # Called with no arguments when the heat level reaches critical. True means the owner's note is queued.
        self.alert_hook = self.notify.thermal_alert
        self.gate = ModelGate(lambda: self.thermal.policy().model_slots)
        for model in (models.values() if isinstance(models, dict) else []):
            if isinstance(model, RoutedModel):
                model.gate = self.gate
                model.route_hint = self.thermal.route_hint
        self.worker = BackgroundWorker(self.background, self.workspaces,
                                       desktop=DesktopTools(desktop_backend, dry_run=desktop_dry_run,
                                                            blocklist=desktop_blocklist),
                                       pace=lambda: self.thermal.policy().pace_s,
                                       paused=lambda: self.thermal.policy().paused, gate=self.gate)
        self.worker.idle_hook = self.run_due_jobs  # the daily credit report runs on idle ticks, once a day
        # Fix anything another account could read or write, and remember what was fixed for the log.
        check_home(root)  # refuses a folder that is not ours, before anything is changed in it
        self.worker.user_exists = self._user_exists  # see BackgroundWorker
        self.startup_report = secure_tree(root)
        if self.startup_report["fixed"]:
            self.auth_journal.append("server", "perms_fixed", count=self.startup_report["fixed"])

    def _user_exists(self, user_id: str) -> bool:
        """Asked from the worker's thread. The lock matters: two threads reading over one database connection at once can
        each get the other's answer or none, and a session that finds no user is ended."""
        with self._users_lock:
            return self.users.get(user_id) is not None

    def _user_id_by_name(self, name: str) -> str | None:
        user = self.find_user(name)
        return user.id if user else None

    # --- users and sessions ----------------------------------------------

    def create_user(self, name: object) -> dict[str, Any]:
        """Called from the local command line, or from the API by an admin with the admin key."""
        with self._users_lock:
            self.auth_journal.append("server", "user_create_started")  # first: no line, no account
            try:
                user, key = self.users.create(name)
            except NameTaken as exc:
                raise ApiError(409, str(exc)) from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self._closing(user.id, "user_created")
            return {"user": asdict(user), "key": key}

    def _closing(self, who: str, event: str, journal: Journal | None = None, **fields: Any) -> None:
        """The line after a change whose "started" line is already on disk. The change has happened, so a failed
        write is printed and not raised: an error would lose a new key, or invite a second try."""
        try:
            (journal or self.auth_journal).append(who, event, **fields)
        except (JournalError, OSError) as exc:
            print(f"log: {event} happened, but its line could not be written ({type(exc).__name__})", file=sys.stderr)

    def _closing_for(self, user_id: str, event: str, **fields: Any) -> None:
        """The same in the user's own journal, when it is not open yet. Opening a damaged one fails too."""
        try:
            with self.workspaces.locked(user_id) as ws:
                self._closing(user_id, event, ws.journal, **fields)
        except (JournalError, OSError) as exc:
            print(f"log: {event} happened, but the user's log could not be opened ({type(exc).__name__})", file=sys.stderr)

    @contextlib.contextmanager
    def _goes_on(self, what: str) -> Iterator[None]:
        """One step after a key was changed: a failure is printed, and the steps after it still run."""
        try:
            yield
        except Exception as exc:
            print(f"WARNING: the key was changed, but {what} failed ({type(exc).__name__})", file=sys.stderr)

    def is_notify_owner(self, user: User) -> bool:
        """Only the user named by owner_contact in notify.json may read the family's alert settings."""
        try:
            owner = self.notify.config().owner_contact
        except NotifyConfigError:  # a broken file names no owner
            return False
        return bool(owner) and user.name == owner

    def notify_contacts(self) -> list[dict[str, Any]]:
        """Each family member's alert settings. Owner only (see is_notify_owner). The phone number is cut to its
        last four digits, and nothing else about the contact (addresses, keys, offsets) is included."""
        with self._users_lock:
            users = self.users.all()
        out = []
        for u in users:
            c = self.notify.contacts.get(u.id)
            out.append({"name": u.name, "enabled": c.enabled, "channel": c.channel,
                        "phone_tail": c.phone[-4:] if c.phone else "", "language": c.language,
                        "quiet_start": c.quiet_start, "quiet_end": c.quiet_end,
                        "calls": c.call_enabled, "calls_respect_quiet": c.calls_respect_quiet})
        return out

    def find_user(self, name: object) -> User | None:
        """Used by the local command line only. Login still needs the key."""
        with self._users_lock:
            return self.users.find_by_name(name)

    def _urgent(self, owner: str, kind: str, key: str) -> None:
        """Send an urgent event to the hook, if one is set. Never raises."""
        hook = self.on_urgent
        if hook is None:
            return
        try:
            hook(owner, kind, key)
        except Exception:
            self.auth_journal.append("server", "urgent_hook_failed", reason=kind)

    def _auth_fail(self, who: str, event: str, reason: str, **fields: Any) -> None:
        """Write a failed-login line, at most AUTH_LINES_PER_MINUTE a minute. A flood of wrong
        keys cannot fill the disk: the lines past the cap are counted and written as one summary."""
        self._capped_line(self._fail_window, "auth_lines_suppressed", who, event, reason, fields)

    def _capped_line(self, window: list, summary: str, who: str, event: str, reason: str, fields: dict[str, Any]) -> None:
        now = self._clock()
        with self._fail_lock:
            start, written, suppressed = window
            if now - start >= 60:
                if suppressed:
                    self.auth_journal.append("server", summary, count=suppressed)
                start, written, suppressed = now, 0, 0
            if written < AUTH_LINES_PER_MINUTE:
                written += 1
                self.auth_journal.append(who, event, reason=reason, **fields)
            else:
                suppressed += 1
            window[:] = [start, written, suppressed]

    def login(self, name: object, key: object, source: str = "local",
              device: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._users_lock:
            if device is not None:
                # A device key is for one account only. Check that before the password, and answer the
                # same way either way, so a device of another account cannot tell right keys from wrong.
                owner = self.users.find_by_name(name)
                if owner is None or owner.id != device["user_id"]:
                    self._auth_fail(_anon(name), "login_wrong_device", "device belongs to another account")
                    raise ApiError(401, "wrong name or key")
            try:
                token, user = self.users.login(name, key, source)
            except LockedOut:
                self._auth_fail(_anon(name), "login_locked", "too many attempts")
                raise ApiError(429, "too many attempts; wait and try again") from None
            except LoginFailed:
                self._auth_fail(_anon(name), "login_failed", "wrong name or key")
                raise ApiError(401, "wrong name or key") from None
            except Disabled:
                self._auth_fail(_anon(name), "login_disabled", "account disabled")
                raise ApiError(403, "this account is disabled") from None
            if device is not None:
                tokens = self._device_tokens.setdefault(device["id"], [])
                tokens.append(token)
                del tokens[:-20]  # at most 20 live sessions remembered per device
                self.auth_journal.append(user.id, "login_ok", item=device["id"][:12])
            else:
                self.auth_journal.append(user.id, "login_ok")
            return {"token": token, "expires_in": IDLE_TTL_S, "user": asdict(user)}

    # --- device allow-list ----------------------------------------------

    def add_device(self, name: object, device_name: object) -> dict[str, Any]:
        """Admin only (CLI). The device key is returned once; only its digest is stored."""
        with self._users_lock:
            user = self._find_user(name)
            try:
                label = valid_device_name(device_name)
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            self.auth_journal.append(user.id, "device_add_started")  # first: no line, no device
            device_id, key = self.devices.add(user.id, label, self._clock())
            self._closing(user.id, "device_added", item=device_id[:12])
        return {"device": {"id": device_id, "name": label, "user": user.name}, "key": key}

    def list_devices(self) -> list[dict[str, Any]]:
        with self._users_lock:
            return self.devices.list()

    def revoke_device(self, ref: object) -> dict[str, Any]:
        """Admin only (CLI). Refuses the device's key at once, ends the sessions started from it, and
        lets a request already in flight finish."""
        with self._users_lock:
            try:
                row = self.devices.find(ref)
            except DeviceError as exc:
                raise ApiError(404, str(exc)) from None
            self.devices.revoke(row["id"])
            record_change("device_revoked", device=row["id"])
            for token in self._device_tokens.pop(row["id"], []):
                self.users.logout(token)
            self.auth_journal.append(row["user_id"], "device_revoked", item=row["id"][:12])
        self.slots.end(row["id"])
        return {"device": {"id": row["id"], "name": row["name"]}}

    def sweep_revoked_devices(self) -> None:
        """Drop what a device that is no longer usable still holds in this server: its slot, and the sessions started
        from it. It was revoked, or its account was disabled or deleted. That may have come from the command line, in
        another process, so this checks the tables, not only what this process did."""
        with self._users_lock:
            holding = set(self._device_tokens) | self.slots.holders()
            for device_id in holding - self.devices.usable_ids():
                for token in self._device_tokens.pop(device_id, []):
                    self.users.logout(token)
                self.slots.end(device_id)

    def forget_device_slot(self, device_id: str) -> None:
        """A request that did not log in holds no slot: called when a login from this device fails."""
        self.slots.end(device_id)

    def device_for_key(self, key: object) -> dict[str, Any] | None:
        with self._users_lock:
            return self.devices.for_key(key)

    def admit_device(self, device: dict[str, Any]) -> None:
        """Count this request against the device limit. Raises 429 when the device is new and the
        limit is full. Pair every successful call with release_device."""
        try:
            self.slots.admit(device["id"], device["name"])
        except DeviceLimit as exc:
            self._auth_fail(device["id"][:12], "device_refused", "device limit reached")
            raise ApiError(429, f"{self.slots.limit} devices are already in use "
                                f"({', '.join(exc.active)}); wait for one to go idle, or revoke one") from None
        now = self._clock()
        with self._users_lock:
            if now - self._device_saved.get(device["id"], 0.0) >= SAVE_EVERY_S:
                self._device_saved[device["id"]] = now
                self.devices.touch(device["id"], now)

    def release_device(self, device_id: str) -> None:
        self.slots.release(device_id)

    def active_devices(self) -> list[dict[str, Any]]:
        return self.slots.snapshot()

    def set_device_limit(self, limit: int) -> None:
        if not 1 <= limit <= MAX_DEVICES_CEILING:
            raise ValueError(f"the device limit must be 1 to {MAX_DEVICES_CEILING}")
        self.slots.limit = limit

    def step_up(self, user: User, key: object, source: str = "local") -> None:
        """Approving a tier-3 action needs the user's key again, even with a live session, so a
        stolen session token cannot approve on its own. Wrong keys count toward the same lockout."""
        with self._users_lock:
            try:
                ok = self.users.check_key(user.id, key, source)
            except LockedOut:
                raise ApiError(429, "approvals are locked for 15 minutes after wrong keys; logins still work") from None
        if not ok:
            self._auth_fail(user.id, "approval_key_wrong", "approval needs the key again")
            with self._users_lock:
                lock = self.users.approval_lock_key(user.id)
            if lock is not None:  # the alert: written once per lock, when it starts
                with self._users_lock:
                    already = self._alerted_locks.get(user.id) == lock
                    self._alerted_locks[user.id] = lock
                if not already:
                    self.auth_journal.append(user.id, "approval_locked",
                                             reason="5 wrong approval keys; approvals locked 15 minutes")
                    self._urgent(user.id, "approval_locked", lock)
            raise ApiError(403, "approving an action needs your key again")

    def logout(self, token: str | None) -> None:
        with self._users_lock:
            user = self.users.verify(token) if token else None
            if user is None:
                raise ApiError(401, "log in first")
            self.users.logout(token)
            for tokens in self._device_tokens.values():
                if token in tokens:
                    tokens.remove(token)
            self.auth_journal.append(user.id, "logout")

    def reset_key(self, name: object) -> dict[str, Any]:
        """Admin only: called from the local command line, never from the API.

        The reset is stored in the database, so a server running in another process sees it on the
        next request and refuses the old sessions.
        """
        with self._users_lock:
            self.auth_journal.append("server", "key_reset_started")  # first: no line, no new key
            try:
                user, key = self.users.reset_key(name)
            except NoSuchUser:
                raise ApiError(404, "no such user") from None
            except UserError as exc:
                raise ApiError(400, str(exc)) from None
            # The old key is gone from here on, so nothing below may keep the new one from being shown.
            with self._goes_on("stopping their background tasks"):  # and their approvals
                self.background.stop_owner(user.id)
            with self._goes_on("ending their chat approvals"):
                self._revoke_approvals(user.id)
            # Kept outside the backup, so a later restore re-applies this reset (see backup.reapply_resets).
            with self._goes_on("noting it for a later restore"):
                record_change("key_reset", user=user.id, key_hash=hashlib.sha256(key.encode("utf-8")).hexdigest())
            self._closing(user.id, "key_reset", reason="admin reset; sessions ended")
            return {"user": asdict(user), "key": key}

    def rotate_admin_key(self) -> str:
        """Admin only: called from the local command line. Returns the new key once; the old one
        (stored, or from the admin key file or environment) stops working at once, with no restart."""
        self.auth_journal.append("server", "admin_key_rotate_started")  # first: no line, no new key
        key = self.admin_keys.rotate()
        self._closing("server", "admin_key_rotated")
        with self._goes_on("noting it for a later restore"):
            record_change("admin_key", home=home_id(self._home), key_hash=hashlib.sha256(key.encode("utf-8")).hexdigest())
        return key

    # --- user management (admin only: CLI, or the API with the admin key) ----

    def list_users(self) -> list[dict[str, Any]]:
        with self._users_lock:
            return self.users.list_users()

    def set_user_disabled(self, name: object, disabled: bool) -> dict[str, Any]:
        with self._users_lock:
            user = self._find_user(name)
            if not disabled:  # turning an account off never waits for the log; turning it on does
                self.auth_journal.append(user.id, "user_enable_started")
            self.users.set_disabled(user.id, disabled)
            record_change("user_disabled" if disabled else "user_enabled", user=user.id)
        stopped = 0
        if disabled:  # queued and waiting work of this account stops now; nothing else of theirs runs
            stopped = self.background.stop_owner(user.id)
            self._revoke_approvals(user.id)
        with self._users_lock:
            if disabled:
                self._closing(user.id, "user_disabled", count=stopped)
            else:
                self._closing(user.id, "user_enabled", count=stopped)
        return {"user": {"id": user.id, "name": user.name, "disabled": disabled}, "tasks_stopped": stopped}

    def _revoke_approvals(self, user_id: str) -> None:
        try:
            self.workspaces.approvals_for(user_id).revoke_all()
        except (UserGone, JournalError):
            pass  # gone with the account; or their journal is damaged and was never opened, so there are none in memory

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
            self.auth_journal.append("server", "user_delete_started")  # first: no line, no delete
            if not deleting:
                self.users.mark_deleting(user.id)
                record_change("user_deleted", user=user.id)
        self.background.stop_owner(user.id)  # queued and waiting tasks stop; running steps stop at their next check
        self._revoke_approvals(user.id)
        self.workspaces.forget(user.id)  # waits for any chat already running for them
        folder = self.workspaces.root / user.id
        files = sum(1 for p in folder.rglob("*") if p.is_file()) if folder.exists() else 0
        try:
            # Removed under the same lock that gives a running step its folder, so no step can
            # re-create a file in it while it goes.
            with self.workspaces.wipe_lock(user.id):
                if folder.exists():
                    shutil.rmtree(folder, onerror=_clear_readonly)
                logregister.forget_under(folder)  # the owner's delete: these logs are not missed later
        except OSError:
            self.auth_journal.append("server", "user_delete_incomplete", count=files)
            raise ApiError(500, "some of the user's files could not be deleted; run "
                                "'python -m mahiki delete-user NAME --finish' once they are free") from None
        self.background.purge_owner(user.id)
        self.notify.forget(user.id)  # waiting messages hold their phone number
        with self._users_lock:
            self.devices.forget_user(user.id)
            self.users.delete_row(user.id, user.name)
        self._closing("server", "user_deleted", count=files)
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
        out = build_status(self.models)
        out["thermal"] = self.thermal.snapshot()
        out["alerts"] = {"paused": self.notify.paused,  # why, or an empty string
                         "undelivered": self.notify.undelivered()}  # attack alerts given up in the last 7 days
        return out

    def start_thermal(self) -> None:
        self.thermal.start()

    def _alerts_paused(self, reason: str) -> None:
        with contextlib.suppress(JournalError, OSError):
            self.auth_journal.append("server", "alerts_paused", reason=reason)

    def _alerts_undelivered(self, count: int, reason: str) -> None:
        with contextlib.suppress(JournalError, OSError):
            self.auth_journal.append("server", "alerts_undelivered", count=count, reason=reason)

    def _thermal_critical(self) -> None:
        try:
            notified = self.alert_hook is not None and self.alert_hook() is not False
        except Exception:  # a failing hook must not stop the limiter
            notified = False
        with contextlib.suppress(JournalError):  # an unusable journal must not cost the owner the alert
            self.auth_journal.append("server", "thermal_alert", state="critical",
                                     reason="owner alert " + ("queued" if notified else "not sent"))

    def _thermal_changed(self, old: str, new: str, source: str, value: float | None) -> None:
        # Server-wide event: no user, no temperature value, only the two levels and the source name.
        with contextlib.suppress(JournalError):
            self.auth_journal.append("server", "thermal_level", state=new, reason=f"{old} to {new} via {source}")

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
            ws.journal.check()  # a damaged journal stops the message here, before anything runs
            # #47: an approval asked in this chat is only usable again in this same conversation (one-offs get
            # a fresh scope, so their approvals can never be reused).
            scope = f"conv:{conversation}" if conversation is not None else f"oneoff:{uuid.uuid4().hex}"
            with approval_scope(scope):
                reply = ws.core.handle(message, session=session)  # the model call runs under this user's lock only
            try:  # tools may have run by now, so an error here must not say that the message failed
                if conversation is not None:
                    # "remember my password is ..." was refused by memory. The history must not keep it either.
                    secret = reply.specialist == "memory" and classify(message) == "credential"
                    ws.history.append(conversation, CREDENTIAL_NOTE if secret else message, reply.text)
                ws.journal.append(
                    user.id, "chat", task_id=reply.task_id, state=reply.state,
                    specialist=reply.specialist, conversation=conversation,
                )
            except (JournalError, OSError, sqlite3.Error) as exc:
                print(f"chat: a reply was given, but it could not be saved ({type(exc).__name__})", file=sys.stderr)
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
            ws.journal.check()  # a damaged journal stops it here
            try:
                cid = ws.history.create()
            except ConversationLimit as exc:
                raise ApiError(409, str(exc)) from None
            self._closing(user.id, "conversation_created", ws.journal, conversation=cid)
            return {"id": cid, "title": "", "turns": 0}

    def get_conversation(self, user: User, cid: str) -> dict[str, Any] | None:
        with self.workspaces.locked(user.id) as ws:
            return ws.history.get(cid)

    def delete_conversation(self, user: User, cid: str) -> bool:
        with self.workspaces.locked(user.id) as ws:
            if not ws.history.exists(cid):
                return False
            ws.journal.append(user.id, "conversation_delete_started", conversation=cid)  # first: no line, no delete
            if not ws.history.delete(cid):
                return False
            self._closing(user.id, "conversation_deleted", ws.journal, conversation=cid)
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
            if not ws.memory.exists(entry_id):
                return False
            ws.journal.append(user.id, "memory_forget_started", item=entry_id)  # first: no line, no delete
            gone = ws.memory.forget(entry_id)
            if gone:
                self._closing(user.id, "memory_forgotten", ws.journal, item=entry_id)
            return gone

    # --- approvals ------------------------------------------------------

    def approvals(self, user: User) -> list[dict[str, Any]]:
        queue = self.workspaces.approvals_for(user.id)
        return [
            {"id": r.id, "task_id": r.task_id, "tool": r.tool, "tier": r.tier, "action": r.action,
             "expires_in": queue.expires_in(r)}
            for r in queue.pending()
        ]

    def decide(self, user: User, request_id: int, approve: bool, *, key: object = None,
               action_hash: str | None = None, require_hash: bool = False, source: str = "local") -> bool:
        """Answer a waiting chat request. Approving always needs the user's key, checked here and not
        only in the HTTP route, so no caller can approve with a session alone. Denying does not."""
        if approve:
            self.step_up(user, key, source)
        try:
            return self.workspaces.approvals_for(user.id).decide(request_id, approve, action_hash, require_hash)
        except ActionChanged as exc:
            raise ApiError(409, str(exc)) from None
        except HashRequired as exc:
            raise ApiError(400, str(exc)) from None

    # --- policy and audit summary (read-only, this user's own files) ----

    def policy_view(self, user: User) -> dict[str, Any]:
        """This user's own policy in plain words. An invalid file is reported with its reason and
        no rules, so nothing is shown as allowed by mistake."""
        with self.workspaces.locked(user.id) as ws:
            policy, error = policy_module.load(ws.folder)
            present = (ws.folder / policy_module.POLICY_FILE).exists()
        if error is not None:
            return {"state": "invalid", "rules": [], "problem": error}
        if policy is None or not present:
            return {"state": "none", "rules": explain_policy(policy_module.Policy()), "problem": None}
        return {"state": "ok", "rules": explain_policy(policy), "problem": None}

    def safe_mode_status(self) -> dict[str, Any]:
        from . import safe_mode
        return safe_mode.read(self._home)

    def safe_mode_set(self, on: bool, by: str) -> dict[str, Any]:
        """Server-wide safe mode: tier 0 only for every user, and background tasks paused. Survives
        restarts. Owner command line only. Journaled."""
        from . import safe_mode
        if not on:  # turning protection on never waits for the log; turning it off does
            self.auth_journal.append(by[:64], "safe_mode_off_started")
        safe_mode.write(self._home, on, by, clock=self._clock)
        self._closing(by[:64], "safe_mode_on" if on else "safe_mode_off")
        return self.safe_mode_status()

    # --- settings -------------------------------------------------------

    def get_settings(self, user: User) -> dict[str, Any]:
        with self.workspaces.locked(user.id) as ws:
            return ws.settings.get()

    def put_settings(self, user: User, patch: object) -> dict[str, Any]:
        with self.workspaces.locked(user.id) as ws:
            ws.journal.append(user.id, "settings_change_started")  # first: no line, no change
            try:
                saved = ws.settings.update(patch)
            except SettingsError as exc:
                raise ApiError(400, str(exc)) from None
            ws.core.rules = saved["rules"]  # takes effect on the next message
            self._closing(user.id, "settings_changed", ws.journal, reason="settings updated")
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
            self._closing_for(user.id, "task_refused", reason=str(exc)[:80])
            conflict = "kill switch" in str(exc) or "too many" in str(exc)
            raise ApiError(409 if conflict else 400, str(exc)) from None
        return self.background.get(user.id, task_id)

    def list_tasks(self, user: User) -> list[dict[str, Any]]:
        return self.background.list(user.id)

    def get_task(self, user: User, task_id: str) -> dict[str, Any] | None:
        return self.background.get(user.id, task_id)

    def cancel_task(self, user: User, task_id: str) -> bool:
        return self.background.cancel(user.id, task_id)

    def decide_task(self, user: User, task_id: str, approve: bool, *, key: object = None,
                    action_hash: str | None = None, require_hash: bool = False, source: str = "local") -> bool:
        """Answer a waiting background task. The same key rule as decide()."""
        if approve:
            self.step_up(user, key, source)
        try:
            return self.background.decide(user.id, task_id, approve, action_hash, require_hash)
        except ApprovalExpired as exc:
            raise ApiError(409, str(exc)) from None
        except ActionChanged as exc:
            raise ApiError(409, str(exc)) from None
        except HashRequired as exc:
            raise ApiError(400, str(exc)) from None

    def stop_my_tasks(self, user: User) -> int:
        """Cancel this user's active tasks only. Other users' tasks are not touched."""
        stopped = self.background.stop_owner(user.id)
        self._closing_for(user.id, "tasks_stopped", count=stopped)
        return stopped

    def kill_status(self) -> dict[str, Any]:
        return self.background.kill_status()

    def audit_summary(self, user: User) -> dict[str, Any]:
        """This user's own summary. Reads only their folder and their own background tasks."""
        with self.workspaces.locked(user.id) as ws:  # serialises with this user's writers
            folder = ws.folder
            background = self.background.approval_events(user.id)
        summary = summarize(folder, background, journal_key=self.workspaces.journal_key)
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
        with self._users_lock:  # called from the worker thread; the users database is shared
            users = [(u.id, self.workspaces.root / u.id) for u in self.users.all()]
        return run_daily(self.workspaces.root, users)

    def kill_set_global(self, engaged: bool, by: str) -> dict[str, Any]:
        """The global switch. Reached only from the local command line or with the admin key.
        On: every active task on the server is cancelled and new tasks are refused."""
        owners = self.background.active_owners() if engaged else []
        if not engaged:
            self.auth_journal.append(by[:64], "kill_switch_off_started")
        cancelled = self.background.set_kill(engaged, by)
        self._closing(by[:64], "kill_switch_on" if engaged else "kill_switch_off", reason=f"{cancelled} tasks cancelled")
        for owner in owners:  # each user's own journal says why their tasks stopped
            try:
                self.workspaces.journal_for(owner).append(owner, "kill_switch", reason="kill switch is on")
            except (JournalError, OSError, UserGone):
                continue  # one unusable journal must not keep the others from being told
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

    def quarantine_logs(self, by: str = "admin key") -> dict[str, Any]:
        """Owner recovery for damaged logs (recovery.py). The caller has checked the admin key."""
        from .recovery import quarantine_logs
        if self.auth_journal.key is None:
            raise ApiError(409, "this server does not sign its logs")
        report = quarantine_logs(self._home, self.auth_journal.key, by)
        self.security_event("log_quarantined", {"address": "server",
                                                "reason": f"{len(report['details'])} log(s) set aside"})
        return report

    def security_event(self, kind: str, fields: dict[str, Any]) -> None:
        """An intrusion defence event (a ban, an unban, a wrong admin key): one journal line, under the same cap as
        failed logins, then the owner's alert hook. Neither a full cap nor an unusable journal stops the alert."""
        address = str(fields.get("address", ""))[:64]
        with contextlib.suppress(JournalError, OSError):
            line = ("server", "security_" + kind, str(fields.get("reason", ""))[:120],
                    {"address": address, "seconds": fields.get("seconds", 0), "strikes": fields.get("strikes", 0)})
            if kind in LOUD_EVENTS:
                self._capped_line(self._event_window, "security_lines_suppressed", *line)
            else:
                self._capped_line(self._fail_window, "auth_lines_suppressed", *line)
        if self.on_alert is None:
            return
        try:
            self.on_alert({**fields, "kind": kind, "address": address})
        except Exception:  # a failing hook never changes the answer to a request
            with contextlib.suppress(JournalError, OSError):
                self._auth_fail("server", "security_alert_failed", "the alert hook failed", address=address)

    def close(self) -> None:
        self.thermal.stop()
        self.worker.stop()
        self.notify.stop()
        self.background.close()
        self.workspaces.close()
        with self._users_lock:
            self.users.close()
