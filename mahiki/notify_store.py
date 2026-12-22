"""Family alerts, part 2: per-user contacts, the durable outbox and the sender.

- Contacts: one JSON file per user (users/<id>/notify.json, owner-only). Phone, channel, quiet hours.
- Outbox: SQLite. A message is written before any send, so it survives a restart or an outage.
  Sent and failed rows lose their text and number. Only ids, state and a short reason stay.
- Sending goes through a ToolGateway tool, notify.send (tier 2). An egress hook allows only the
  hosts of the configured adapters. Rate limits, quiet hours and retries are applied in flush().
- Order of a send: the attempt is counted, the row leaves the queue, the audit line is written, then the message
  goes out. So an unwritable audit log pauses the sender with nothing sent, and a crash never sends a text twice.
- One send at a time, across processes (sender.lock): the server and `notify test` never send the same row twice, and
  a row found half-sent under the lock was left by a crash. Opening the outbox changes no row.
- Hard limits: every attempt that may have reached a phone counts, per user, per phone number and in total.
  Security alerts have their own small limit and go first, so ordinary texts cannot hold them up.
- Offline: Transient errors back off (1 min, doubling, capped at 6 h). A message expires after 72 h.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .chainlog import ChainBroken
from .dbcheck import refuse_planted
from .gateway import Denied, ToolGateway
from .guardrails import default_hooks
from .journal import file_lock
from .notify import CONFIG_NAME, ConfigError, NotifyConfig, NotifyError, Permanent, Transient, load_config, valid_phone
from .notify_summary import summary_for
from .notify_templates import LANGUAGES, text_for
from .workspace import USER_DIR

CHANNELS = ("sms", "whatsapp")
URGENT_KINDS = ("approval_needed", "kill_switch", "credit_low", "approval_locked")
SECURITY_KINDS = ("banned", "entry_locked", "entry_spike")  # event kinds from the intrusion defence
SECURITY_KIND = "security_alert"  # the outbox kind of a text about an attack
SECURITY_PER_HOUR = 3  # its own limit per user; the alert itself is queued at most once an hour
MAX_QUEUED_SECURITY = 10
MAX_ATTEMPTS = 40
MAX_UNSURE = 3  # tries that ended without a clear answer: each of them may have been delivered
MAX_UNSURE_SECURITY = 5  # an attack alert that comes twice is better than one that is lost
UNSURE_WAITS_S = (300, 3600, 6 * 3600, 12 * 3600)  # spread out, so a gateway that is down for hours does not use them up
MAX_AGE_S = 72 * 3600
MAX_BACKOFF_S = 6 * 3600
MAX_QUEUED_PER_USER = 200
RATE_RETRY_S = 300
BATCH = 50
HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    dedupe TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'en',
    to_number TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL,
    created REAL NOT NULL,
    sent_at REAL,
    last_error TEXT NOT NULL DEFAULT '',
    provider_id TEXT NOT NULL DEFAULT '',
    unsure INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (state, next_at);
CREATE INDEX IF NOT EXISTS outbox_rate ON outbox (owner, state, sent_at, channel);
CREATE TABLE IF NOT EXISTS sends (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    owner TEXT NOT NULL,
    to_number TEXT NOT NULL,
    call INTEGER NOT NULL,
    security INTEGER NOT NULL
);
"""


class ContactError(ValueError):
    pass


@dataclass
class Contact:
    phone: str = ""
    channel: str = "sms"
    language: str = "en"  # "en" or "hi": the text language of every message to this contact
    quiet_start: str = "22:00"  # local time; no messages from start to end
    quiet_end: str = "07:00"
    utc_offset_min: int = 0  # fixed offset of the user's local time, for example 330 for India
    enabled: bool = False
    call_enabled: bool = False  # urgent voice calls only; off by default
    calls_respect_quiet: bool = False  # False: urgent calls ignore quiet hours (the default)

    def check(self) -> None:
        if self.phone and not valid_phone(self.phone):
            raise ContactError("phone must be E.164, for example +919812345678")
        if self.channel not in CHANNELS:
            raise ContactError("channel must be sms or whatsapp")
        if self.language not in LANGUAGES:
            raise ContactError("language must be en or hi")
        for value in (self.quiet_start, self.quiet_end):
            if not re.fullmatch(HHMM, str(value)):
                raise ContactError("quiet hours must be HH:MM")
        if isinstance(self.utc_offset_min, bool) or not isinstance(self.utc_offset_min, int) \
                or not -720 <= self.utc_offset_min <= 840:
            raise ContactError("utc offset must be whole minutes between -720 and 840")
        if (self.enabled or self.call_enabled) and not valid_phone(self.phone):
            raise ContactError("a phone number is needed before alerts or calls can be turned on")


class Contacts:
    FIELDS = {f for f in Contact.__dataclass_fields__}

    def __init__(self, users_root: Path) -> None:
        self.root = Path(users_root)

    def _path(self, user_id: str) -> Path:
        if not USER_DIR.fullmatch(user_id):
            raise ValueError("bad user id")
        return self.root / user_id / "notify_contact.json"

    def get(self, user_id: str) -> Contact:
        path = self._path(user_id)
        if not path.is_file():
            return Contact()
        data = json.loads(path.read_text(encoding="utf-8"))
        return Contact(**{k: v for k, v in data.items() if k in self.FIELDS})

    def set(self, user_id: str, contact: Contact) -> None:
        contact.check()
        path = self._path(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(asdict(contact), fh)
        os.replace(temp, path)


def _minutes(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def quiet_until(contact: Contact, now: float) -> float | None:
    """If `now` is inside the user's quiet hours, the UTC time they end. Otherwise None."""
    if contact.quiet_start == contact.quiet_end:
        return None
    local = datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=contact.utc_offset_min)
    minute = local.hour * 60 + local.minute
    start, end = _minutes(contact.quiet_start), _minutes(contact.quiet_end)
    if start < end:
        inside = start <= minute < end
    else:  # the window crosses midnight
        inside = minute >= start or minute < end
    if not inside:
        return None
    wait_min = (end - minute) % 1440
    return now + wait_min * 60 - local.second


def _egress_hook(allowed: frozenset[str]):
    """Tier-2 call check: the target host must be one of the configured adapters' hosts."""
    def hook(task_id: str, tool: str, args: dict[str, Any]) -> str | None:
        if args.get("host") not in allowed:
            return "host is not on the egress allow-list"
        return None
    return hook


class NotifyService:
    def __init__(self, root: str | Path, background, clock=time.time, config: NotifyConfig | None = None,
                 resolve_user=None) -> None:
        self.root = Path(root)
        self.clock = clock
        self.background = background
        self.resolve_user = resolve_user  # name -> user id, or None; used for owner_contact only
        self.contacts = Contacts(self.root / "users")
        self._fixed_config = config  # tests pass one; the server reads notify.json on every pass
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        (self.root / "notify").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.root / "notify" / "outbox.db"), check_same_thread=False)
        refuse_planted(self.db, "outbox.db")
        self.db.row_factory = sqlite3.Row
        self.paused = ""  # why the sender is paused, or empty
        self.on_pause = None  # called with the reason when the sender pauses
        self.on_undelivered = None  # called with (count, reason) when attack alerts are given up
        self.db.executescript(SCHEMA)
        if "unsure" not in [row["name"] for row in self.db.execute("PRAGMA table_info(outbox)")]:
            with contextlib.suppress(sqlite3.OperationalError):  # another process added it just now
                self.db.execute("ALTER TABLE outbox ADD COLUMN unsure INTEGER NOT NULL DEFAULT 0")
        self.db.commit()

    # --- config ------------------------------------------------------------

    def config(self) -> NotifyConfig:
        if self._fixed_config is not None:
            return self._fixed_config
        return load_config(self.root / CONFIG_NAME)

    # --- queueing ----------------------------------------------------------

    def enqueue(self, owner: str, dedupe: str, kind: str, text: str, urgent: bool = False) -> str:
        """Write one message to the outbox. Returns queued, duplicate, off, no_contact, no_adapter,
        no_call (urgent, but calls are not on for this user) or full. Text is in the contact's language."""
        config = self.config()
        if not config.enabled:
            return "off"
        contact = self.contacts.get(owner)
        if not contact.enabled or not valid_phone(contact.phone):
            return "no_contact"
        if urgent:
            if not contact.call_enabled:
                return "no_call"
            channel = "call"
        else:
            channel = contact.channel
        if config.adapter_for(channel) is None:
            return "no_adapter"
        with self._lock:
            security = kind == SECURITY_KIND
            queued = self.db.execute(
                "SELECT COUNT(*) FROM outbox WHERE owner = ? AND state = 'queued' AND (kind = ?) = ?",
                (owner, SECURITY_KIND, security)).fetchone()[0]
            if queued >= (MAX_QUEUED_SECURITY if security else MAX_QUEUED_PER_USER):
                return "full"
            now = self.clock()
            cur = self.db.execute(
                "INSERT OR IGNORE INTO outbox (id, owner, dedupe, kind, channel, lang, to_number, body, state, "
                "attempts, next_at, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?)",
                (uuid.uuid4().hex, owner, dedupe[:120], kind[:40], channel, contact.language,
                 contact.phone, text[:600], now, now))
            self.db.commit()
            return "queued" if cur.rowcount == 1 else "duplicate"

    def urgent(self, owner: str, kind: str, key: str) -> str:
        """An urgent event for one user: a voice call, if that user has calls on. Only these kinds exist:
        approval_needed, kill_switch, credit_low, approval_locked. `key` makes each event send once (dedupe)."""
        if kind not in URGENT_KINDS:
            raise ValueError("unknown urgent kind")
        lang = self.contacts.get(owner).language
        text = text_for(lang, kind)
        return self.enqueue(owner, f"urgent:{owner}:{kind}:{key}", f"urgent_{kind}", text, urgent=True)

    def on_urgent_event(self, owner: str, kind: str, key: str) -> None:
        """Called by the background store. Never raises.

        An idle kill switch (no task affected) has no owner of its own. It goes as a text to the user
        named by owner_contact in notify.json, and to nobody if that is not set.
        """
        try:
            if kind == "kill_switch_idle":
                self._idle_kill_notice(key)
                return
            self.urgent(owner, kind, key)
        except Exception as exc:
            print(f"notify: could not queue an urgent call ({type(exc).__name__})", file=sys.stderr)

    def security_alert(self, event: dict) -> str:
        """Text the owner (owner_contact) about an intrusion ban or a passphrase attack. At most one an hour,
        so an attacker cannot use up the owner's message limit. The address is not sent. Never raises."""
        try:
            if event.get("kind") not in SECURITY_KINDS:
                return "ignored"
            return self._owner_note("security", SECURITY_KIND)
        except Exception as exc:  # called while a request is being answered: it must not break it
            print(f"notify: could not queue a security alert ({type(exc).__name__})", file=sys.stderr)
            return "error"

    def _owner_note(self, template: str, kind: str) -> str:
        """One text to owner_contact, at most one an hour for each kind."""
        name = self.config().owner_contact
        owner = self.resolve_user(name) if name and self.resolve_user is not None else None
        if not owner:
            return "no_contact"
        text = text_for(self.contacts.get(owner).language, template)
        return self.enqueue(owner, f"{template}:{owner}:{int(self.clock() // 3600)}", kind, text)

    def thermal_alert(self) -> bool:
        """The computer is critically hot. True when a text to the owner was queued. Never raises."""
        try:
            return self._owner_note("thermal", "thermal_alert") == "queued"
        except Exception as exc:
            print(f"notify: could not queue a heat alert ({type(exc).__name__})", file=sys.stderr)
            return False

    def forget(self, owner: str) -> int:
        """Remove every message of a deleted account, sent or not."""
        with self._lock:
            gone = self.db.execute("DELETE FROM outbox WHERE owner = ?", (owner,)).rowcount
            self.db.execute("DELETE FROM sends WHERE owner = ?", (owner,))
            self.db.commit()
        return gone

    def on_task_finished(self, owner: str, task_id: str) -> None:
        """Called by the background store after a task ends. Never raises: it must not break the queue."""
        try:
            view = self.background.get(owner, task_id, with_log=False)  # owner-scoped: other users get None
            if view is None:
                return
            contact = self.contacts.get(owner)
            text = summary_for(view, contact.utc_offset_min, contact.language)
            if text is None:
                return
            self.enqueue(owner, f"task:{task_id}:{view['state']}", "task_summary", text)
        except Exception as exc:  # the reason is logged by type only; no message text
            print(f"notify: could not queue a summary ({type(exc).__name__})", file=sys.stderr)

    def _idle_kill_notice(self, key: str) -> None:
        name = self.config().owner_contact
        if not name or self.resolve_user is None:
            return
        owner = self.resolve_user(name)
        if not owner:
            return
        lang = self.contacts.get(owner).language
        self.enqueue(owner, f"kill_idle:{owner}:{key}", "kill_switch_idle", text_for(lang, "kill_switch"))

    # --- sending -----------------------------------------------------------

    def _rows_due(self, now: float) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(
                "SELECT * FROM outbox WHERE state = 'queued' AND next_at <= ? ORDER BY kind != ?, created LIMIT ?",
                (now, SECURITY_KIND, BATCH)).fetchall()

    def _sending(self):
        return file_lock(self.root / "notify" / "sender.lock")

    def _due_now(self, row_id: str, now: float) -> sqlite3.Row | None:
        """The row as it is now: another process may have sent or put it off since the list was read."""
        with self._lock:
            return self.db.execute("SELECT * FROM outbox WHERE id = ? AND state = 'queued' AND next_at <= ?",
                                   (row_id, now)).fetchone()

    def _close_interrupted(self) -> None:
        """Rows a crash left half-sent. Nobody is sending while this holds the lock, so no live send is touched."""
        reason = "stopped while sending; it may have been sent"
        with self._sending(), self._lock:
            lost = self._security_rows("state = 'sending'")
            self.db.execute("UPDATE outbox SET state = 'failed', body = '', to_number = '', "
                            "last_error = ? WHERE state = 'sending'", (reason,))
            self.db.commit()
        self._undelivered(lost, reason)

    def _security_rows(self, where: str, *args: Any) -> int:
        return self.db.execute(f"SELECT COUNT(*) FROM outbox WHERE kind = ? AND {where}", (SECURITY_KIND, *args)).fetchone()[0]

    def _undelivered(self, count: int, reason: str) -> None:
        """An attack alert is never given up in silence: the console, the login log and /status say so."""
        if not count:
            return
        print(f"notify: {count} attack alert(s) could not be delivered: {reason}", file=sys.stderr)
        if self.on_undelivered is not None:
            self.on_undelivered(count, reason)

    def undelivered(self) -> int:
        """Attack alerts given up in the last 7 days."""
        with self._lock:
            return self._security_rows("state = 'failed' AND created > ?", self.clock() - 7 * 86400)

    def _expire(self, now: float, off: bool) -> None:
        """With alerts turned off, an old message is closed as "off": nobody expected it, so it is not a lost alert."""
        with self._lock:
            lost = 0 if off else self._security_rows("state = 'queued' AND created < ?", now - MAX_AGE_S)
            self.db.execute(
                "UPDATE outbox SET state = ?, body = '', to_number = '', last_error = 'expired: not sent in 72 hours' "
                "WHERE state = 'queued' AND created < ?", ("off" if off else "failed", now - MAX_AGE_S,))
            self.db.commit()
        self._undelivered(lost, "not sent in 72 hours")

    def _over_rate(self, row: sqlite3.Row, config: NotifyConfig, now: float) -> bool:
        """Attempts in the last hour. Texts count per user, per phone number and in total. Calls and security alerts
        each have their own, lower, limit."""
        call, security = row["channel"] == "call", row["kind"] == SECURITY_KIND
        with self._lock:
            self.db.execute("DELETE FROM sends WHERE at < ?", (now - 3600,))
            self.db.commit()
            mine = self.db.execute(
                "SELECT COUNT(*) FROM sends WHERE (owner = ? OR to_number = ?) AND call = ? AND security = ?",
                (row["owner"], row["to_number"], call, security)).fetchone()[0]
            total = self.db.execute("SELECT COUNT(*) FROM sends WHERE call = 0 AND security = 0").fetchone()[0]
        if security:
            return mine >= SECURITY_PER_HOUR
        if call:
            return mine >= config.calls_per_user_per_hour
        return mine >= config.per_user_per_hour or total >= config.total_per_hour

    def _begin(self, row: sqlite3.Row, now: float) -> int:
        """Count the attempt and take the row out of the queue, before anything is sent."""
        with self._lock:
            send = self.db.execute(
                "INSERT INTO sends (at, owner, to_number, call, security) VALUES (?, ?, ?, ?, ?)",
                (now, row["owner"], row["to_number"], row["channel"] == "call", row["kind"] == SECURITY_KIND)).lastrowid
            self.db.execute("UPDATE outbox SET state = 'sending' WHERE id = ?", (row["id"],))
            self.db.commit()
        return send

    def _uncount(self, send: int) -> None:
        """Nothing reached the phone, so the attempt does not use up the limit."""
        with self._lock:
            self.db.execute("DELETE FROM sends WHERE id = ?", (send,))
            self.db.commit()

    def _pause(self, reason: str) -> None:
        if self.paused == reason:
            return
        self.paused = reason
        print(f"notify: alerts are paused: {reason}", file=sys.stderr)
        if self.on_pause is not None:
            self.on_pause(reason)

    def _reschedule(self, row_id: str, at: float, attempts: int | None = None, error: str = "", unsure: int = 0) -> None:
        """Back into the queue. A row that is already closed has no text any more and stays closed."""
        with self._lock:
            if attempts is None:
                self.db.execute("UPDATE outbox SET next_at = ?, state = 'queued' WHERE id = ? "
                                "AND state IN ('queued', 'sending')", (at, row_id))
            else:
                self.db.execute("UPDATE outbox SET next_at = ?, state = 'queued', attempts = ?, last_error = ?, unsure = ? "
                                "WHERE id = ? AND state IN ('queued', 'sending')",
                                (at, attempts, error[:120], unsure, row_id))
            self.db.commit()

    def _close_row(self, row_id: str, state: str, error: str = "", provider_id: str = "", now: float = 0.0) -> None:
        """Sent or failed: the text and the number are removed. Only the id, state and reason remain."""
        with self._lock:
            self.db.execute(
                "UPDATE outbox SET state = ?, body = '', to_number = '', last_error = ?, provider_id = ?, "
                "sent_at = ? WHERE id = ?",
                (state, error[:120], provider_id[:64], now if state == "sent" else None, row_id))
            self.db.commit()

    @staticmethod
    def _deliver(adapter, args: dict[str, Any]) -> str:
        try:
            return adapter.send(args["to"], args["text"], args["lang"])
        except NotifyError:
            raise
        except Exception as exc:  # unknown: treated as sent without an answer, so it is not repeated for long
            raise Transient(f"sender error ({type(exc).__name__})", maybe_sent=True) from None

    def _send(self, owner: str, row: sqlite3.Row, adapter) -> str:
        gateway = ToolGateway(
            self.root / "notify" / "sandbox",
            audit_path=self.root / "notify" / "audit.jsonl",
            hooks=[*default_hooks(), _egress_hook(self.config().allowed_hosts())],
            handlers={"notify.send": lambda args: self._deliver(adapter, args)},
        )
        args = {"to": row["to_number"], "text": row["body"], "lang": row["lang"], "host": adapter.host}
        return gateway.call(row["id"], "notify.send", args, frozenset({"notify.send"}))

    def flush(self, now: float | None = None) -> dict[str, int]:
        """One pass over the due messages. Safe to call often; nothing is sent when notifications are off."""
        now = self.clock() if now is None else now
        counts = {"sent": 0, "deferred": 0, "retry": 0, "failed": 0}
        config = self.config()  # ConfigError propagates to the caller, who reports it
        self._close_interrupted()
        self._expire(now, off=not config.enabled)
        if not config.enabled:
            return counts
        for listed in self._rows_due(now):
            with self._sending():
                row = self._due_now(listed["id"], now)
                if row is not None and not self._send_row(row, config, now, counts):
                    break
        return counts

    def _send_row(self, row: sqlite3.Row, config: NotifyConfig, now: float, counts: dict[str, int]) -> bool:
        """One message, under the sender's lock. False when the sender must pause."""
        owner = row["owner"]
        contact = self.contacts.get(owner)
        if not contact.enabled:
            self._close_row(row["id"], "off", "alerts are off for this user")  # the owner's choice, not a lost alert
            counts["failed"] += 1
            return True
        calls_bypass = row["channel"] == "call" and not contact.calls_respect_quiet
        until = None if calls_bypass else quiet_until(contact, now)
        if until is not None:
            self._reschedule(row["id"], until)
            counts["deferred"] += 1
            return True
        if self._over_rate(row, config, now):
            self._reschedule(row["id"], now + RATE_RETRY_S)
            counts["deferred"] += 1
            return True
        adapter = config.adapter_for(row["channel"])
        if adapter is None:
            self._reschedule(row["id"], now + RATE_RETRY_S)
            counts["deferred"] += 1
            return True
        send = self._begin(row, now)
        try:
            provider_id = self._send(owner, row, adapter)
        except (Denied, Permanent) as exc:
            self._uncount(send)
            self._close_row(row["id"], "failed", str(exc))
            self._undelivered(row["kind"] == SECURITY_KIND, str(exc))
            counts["failed"] += 1
        except (ChainBroken, OSError):  # before the send: the audit line could not be written
            self._uncount(send)
            self._reschedule(row["id"], now + RATE_RETRY_S)
            counts["deferred"] += 1
            self._pause("the alert log failed its check or cannot be written (docs/SECURITY.md)")
            return False
        except Transient as exc:
            attempts = row["attempts"] + 1
            unsure = row["unsure"] + exc.maybe_sent  # counted apart, so an outage before it does not cost a retry
            if not exc.maybe_sent:
                self._uncount(send)
            security = row["kind"] == SECURITY_KIND
            if attempts >= MAX_ATTEMPTS or unsure >= (MAX_UNSURE_SECURITY if security else MAX_UNSURE):
                self._close_row(row["id"], "failed", f"gave up after {attempts} tries: {exc}")
                self._undelivered(security, f"gave up after {attempts} tries: {exc}")
                counts["failed"] += 1
            else:
                wait = UNSURE_WAITS_S[unsure - 1] if exc.maybe_sent else min(60 * 2 ** min(attempts, 20), MAX_BACKOFF_S)
                self._reschedule(row["id"], now + wait, attempts, str(exc), unsure)
                counts["retry"] += 1
        else:
            self._close_row(row["id"], "sent", provider_id=provider_id, now=now)
            counts["sent"] += 1
            self.paused = ""
        return True

    # --- background thread ---------------------------------------------------

    def start(self, interval: float = 30.0) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while True:
                try:
                    self.flush()
                except ConfigError as exc:
                    print(f"notify: {exc}", file=sys.stderr)
                except Exception as exc:  # no message text or credentials in the log
                    print(f"notify: sender pass failed ({type(exc).__name__})", file=sys.stderr)
                if self._stop.wait(interval):
                    return

        self._thread = threading.Thread(target=loop, name="mahiki-notify", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        with self._lock:
            self.db.close()

    # --- reading (for the command line) ----------------------------------------

    def status(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, owner, channel, state, attempts, next_at, created, sent_at, last_error "
                "FROM outbox ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def state_of(self, row_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.db.execute(
                "SELECT state, attempts, last_error FROM outbox WHERE id = ?", (row_id,)).fetchone()
        return dict(row) if row else None

    def latest_for(self, dedupe: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.db.execute(
                "SELECT id, state, attempts, last_error FROM outbox WHERE dedupe = ?", (dedupe,)).fetchone()
        return dict(row) if row else None
