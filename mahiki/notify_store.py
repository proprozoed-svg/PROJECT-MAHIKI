"""Family alerts, part 2: per-user contacts, the durable outbox and the sender.

- Contacts: one JSON file per user (users/<id>/notify.json, owner-only). Phone, channel, quiet hours.
- Outbox: SQLite. A message is written before any send, so it survives a restart or an outage.
  Sent and failed rows lose their text and number. Only ids, state and a short reason stay.
- Sending goes through a ToolGateway tool, notify.send (tier 2). An egress hook allows only the
  hosts of the configured adapters. Rate limits, quiet hours and retries are applied in flush().
- Offline: Transient errors back off (1 min, doubling, capped at 6 h). A message expires after 72 h.
"""
from __future__ import annotations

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

from .gateway import Denied, ToolGateway
from .guardrails import default_hooks
from .notify import CONFIG_NAME, ConfigError, NotifyConfig, NotifyError, Permanent, Transient, load_config, valid_phone
from .notify_digest import build_digest
from .notify_summary import summary_for
from .notify_templates import LANGUAGES, text_for
from .workspace import USER_DIR

DIGEST_TOOL = "notify.send_digest"  # the approval name: one approval per exact digest text
AWAITING = "awaiting_approval"

CHANNELS = ("sms", "whatsapp")
URGENT_KINDS = ("approval_needed", "kill_switch", "credit_low")
MAX_ATTEMPTS = 40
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
    provider_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (state, next_at);
CREATE INDEX IF NOT EXISTS outbox_rate ON outbox (owner, state, sent_at, channel);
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
    digest: bool = False  # the daily digest of this person's own tasks; off by default
    digest_hour: int = 21  # local hour from which the digest is prepared (once a day)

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
        if isinstance(self.digest_hour, bool) or not isinstance(self.digest_hour, int) or not 0 <= self.digest_hour <= 23:
            raise ContactError("digest hour must be a whole number from 0 to 23")
        if (self.enabled or self.call_enabled or self.digest) and not valid_phone(self.phone):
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
                 resolve_user=None, approvals_for=None) -> None:
        self.root = Path(root)
        self.clock = clock
        self.background = background
        self.resolve_user = resolve_user  # name -> user id, or None; used for owner_contact only
        self.approvals_for = approvals_for  # user id -> that user's ApprovalQueue; digests need it
        self.contacts = Contacts(self.root / "users")
        self._fixed_config = config  # tests pass one; the server reads notify.json on every pass
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        (self.root / "notify").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.root / "notify" / "outbox.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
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
            queued = self.db.execute(
                "SELECT COUNT(*) FROM outbox WHERE owner = ? AND state = 'queued'", (owner,)).fetchone()[0]
            if queued >= MAX_QUEUED_PER_USER:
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
        approval_needed, kill_switch, credit_low. `key` makes each event send once (dedupe)."""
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
                "SELECT * FROM outbox WHERE state = 'queued' AND next_at <= ? ORDER BY created LIMIT ?",
                (now, BATCH)).fetchall()

    def _expire(self, now: float) -> None:
        with self._lock:
            self.db.execute(
                "UPDATE outbox SET state = 'failed', body = '', to_number = '', last_error = 'expired: not sent in 72 hours' "
                "WHERE state IN ('queued', 'awaiting_approval') AND created < ?", (now - MAX_AGE_S,))
            self.db.commit()

    def _over_rate(self, owner: str, config: NotifyConfig, now: float, channel: str) -> bool:
        """Texts count against per-user and total limits. Calls have their own, lower, per-user limit."""
        since = now - 3600
        with self._lock:
            mine = self.db.execute(
                "SELECT COUNT(*) FROM outbox WHERE owner = ? AND state = 'sent' AND sent_at >= ? "
                "AND (channel = 'call') = ?", (owner, since, channel == "call")).fetchone()[0]
            if channel == "call":
                return mine >= config.calls_per_user_per_hour
            total = self.db.execute(
                "SELECT COUNT(*) FROM outbox WHERE state = 'sent' AND sent_at >= ? AND channel != 'call'",
                (since,)).fetchone()[0]
        return mine >= config.per_user_per_hour or total >= config.total_per_hour

    def _reschedule(self, row_id: str, at: float, attempts: int | None = None, error: str = "") -> None:
        with self._lock:
            if attempts is None:
                self.db.execute("UPDATE outbox SET next_at = ? WHERE id = ?", (at, row_id))
            else:
                self.db.execute("UPDATE outbox SET next_at = ?, attempts = ?, last_error = ? WHERE id = ?",
                                (at, attempts, error[:120], row_id))
            self.db.commit()

    def _close_row(self, row_id: str, state: str, error: str = "", provider_id: str = "", now: float = 0.0) -> None:
        """Sent or failed: the text and the number are removed. Only the id, state and reason remain."""
        with self._lock:
            self.db.execute(
                "UPDATE outbox SET state = ?, body = '', to_number = '', last_error = ?, provider_id = ?, "
                "sent_at = ? WHERE id = ?",
                (state, error[:120], provider_id[:64], now if state == "sent" else None, row_id))
            self.db.commit()

    def _send(self, owner: str, row: sqlite3.Row, adapter) -> str:
        gateway = ToolGateway(
            self.root / "notify" / "sandbox",
            audit_path=self.root / "notify" / "audit.jsonl",
            hooks=[*default_hooks(), _egress_hook(self.config().allowed_hosts())],
            handlers={"notify.send": lambda args: adapter.send(args["to"], args["text"], args["lang"])},
        )
        args = {"to": row["to_number"], "text": row["body"], "lang": row["lang"], "host": adapter.host}
        return gateway.call(row["id"], "notify.send", args, frozenset({"notify.send"}))

    def flush(self, now: float | None = None) -> dict[str, int]:
        """One pass over the due messages. Safe to call often; nothing is sent when notifications are off."""
        now = self.clock() if now is None else now
        counts = {"sent": 0, "deferred": 0, "retry": 0, "failed": 0}
        config = self.config()  # ConfigError propagates to the caller, who reports it
        self._expire(now)
        if not config.enabled:
            return counts
        self.queue_due_digests(now)
        for row in self._rows_due(now):
            owner = row["owner"]
            contact = self.contacts.get(owner)
            if not contact.enabled:
                self._close_row(row["id"], "failed", "alerts are off for this user")
                counts["failed"] += 1
                continue
            calls_bypass = row["channel"] == "call" and not contact.calls_respect_quiet
            until = None if calls_bypass else quiet_until(contact, now)
            if until is not None:
                self._reschedule(row["id"], until)
                counts["deferred"] += 1
                continue
            if self._over_rate(owner, config, now, row["channel"]):
                self._reschedule(row["id"], now + RATE_RETRY_S)
                counts["deferred"] += 1
                continue
            adapter = config.adapter_for(row["channel"])
            if adapter is None:
                self._reschedule(row["id"], now + RATE_RETRY_S)
                counts["deferred"] += 1
                continue
            try:
                provider_id = self._send(owner, row, adapter)
            except Transient as exc:
                attempts = row["attempts"] + 1
                if attempts >= MAX_ATTEMPTS:
                    self._close_row(row["id"], "failed", f"gave up after {attempts} tries: {exc}")
                    counts["failed"] += 1
                else:
                    wait = min(60 * 2 ** min(attempts, 20), MAX_BACKOFF_S)
                    self._reschedule(row["id"], now + wait, attempts, str(exc))
                    counts["retry"] += 1
            except (Permanent, Denied, NotifyError) as exc:
                self._close_row(row["id"], "failed", str(exc))
                counts["failed"] += 1
            else:
                self._close_row(row["id"], "sent", provider_id=provider_id, now=now)
                counts["sent"] += 1
        self._digest_pass(now, config)  # digests: counted in the outbox, not in these numbers
        return counts

    # --- daily digest (parked until the recipient approves the exact text) -------

    def queue_digest(self, owner: str, now: float | None = None) -> str:
        """Prepare today's digest for one person and park it as awaiting_approval. Nothing is sent here.

        Returns queued, duplicate (already prepared today), skipped (nothing finished in 24 hours; a marker row
        keeps it from repeating), off, digest_off, no_contact, no_adapter or no_approvals.
        """
        now = self.clock() if now is None else now
        config = self.config()
        if not config.enabled:
            return "off"
        contact = self.contacts.get(owner)
        if not contact.digest:
            return "digest_off"
        if not contact.enabled or not valid_phone(contact.phone):
            return "no_contact"
        if self.approvals_for is None:
            return "no_approvals"  # fail closed: a digest is never sent without an approval queue
        if config.adapter_for(contact.channel) is None:
            return "no_adapter"
        local = datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=contact.utc_offset_min)
        dedupe = f"digest:{owner}:{local:%Y-%m-%d}"
        if self.latest_for(dedupe) is not None:
            return "duplicate"
        views = self.background.list(owner, limit=200)  # owner-scoped: only this person's tasks
        text = build_digest(views, now, contact.language, when=f"{local:%d %b}")
        if text is None:
            self._insert_row(owner, dedupe, "digest", contact, "", "skipped", now)
            return "skipped"
        self._insert_row(owner, dedupe, "digest", contact, text, AWAITING, now)
        return "queued"

    def _insert_row(self, owner: str, dedupe: str, kind: str, contact: Contact, text: str, state: str,
                    now: float) -> str:
        with self._lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO outbox (id, owner, dedupe, kind, channel, lang, to_number, body, state, "
                "attempts, next_at, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (uuid.uuid4().hex, owner, dedupe[:120], kind[:40], contact.channel, contact.language,
                 contact.phone if text else "", text[:600], state, now, now))
            self.db.commit()
            return "queued" if cur.rowcount == 1 else "duplicate"

    def queue_due_digests(self, now: float | None = None) -> int:
        """Once a day per person, after their digest hour (local time), prepare the digest. Never sends."""
        now = self.clock() if now is None else now
        users = self.root / "users"
        if not users.is_dir():
            return 0
        queued = 0
        for entry in users.iterdir():
            if not USER_DIR.fullmatch(entry.name) or not (entry / "notify_contact.json").is_file():
                continue
            try:  # one person's broken settings file must not stop anyone else's digest or alerts
                contact = self.contacts.get(entry.name)
                if not contact.digest:
                    continue
                local = datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=contact.utc_offset_min)
                if local.hour < contact.digest_hour:
                    continue
                if self.queue_digest(entry.name, now) == "queued":
                    queued += 1
            except Exception as exc:  # type only: no settings text or numbers in the log
                print(f"notify: digest not prepared for one user ({type(exc).__name__})", file=sys.stderr)
        return queued

    def _digest_pass(self, now: float, config: NotifyConfig) -> int:
        """Send parked digests whose exact text the recipient has approved. Each approval is spent once.

        No approval yet: the request waits in the recipient's approval list, and nothing is sent.
        Quiet hours, rate limits and a missing adapter hold the digest and do not use up the approval.
        """
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM outbox WHERE state = ? AND next_at <= ? ORDER BY created LIMIT ?",
                (AWAITING, now, BATCH)).fetchall()
        sent = 0
        for row in rows:
            owner = row["owner"]
            try:
                contact = self.contacts.get(owner)
                approvals = self.approvals_for(owner) if self.approvals_for is not None else None
            except Exception as exc:  # one person's broken settings must not stop the others
                print(f"notify: digest skipped for one user ({type(exc).__name__})", file=sys.stderr)
                continue
            if approvals is None or not contact.enabled or not contact.digest:
                continue
            adapter = config.adapter_for(row["channel"])
            if adapter is None:
                self._reschedule(row["id"], now + RATE_RETRY_S)
                continue
            args = {"to": row["to_number"], "text": row["body"], "lang": row["lang"], "host": adapter.host}
            # A no is final: close the row and clear its text. No new question is ever filed for it.
            if approvals.status_for(DIGEST_TOOL, args) == "denied":
                self._close_row(row["id"], "failed", "declined by the recipient")
                continue
            # The yes covers one number. If the person changed their number since, nothing goes out.
            if row["to_number"] != contact.phone:
                self._close_row(row["id"], "failed", "number changed since the digest was prepared")
                continue
            if quiet_until(contact, now) is not None or self._over_rate(owner, config, now, row["channel"]):
                self._reschedule(row["id"], now + RATE_RETRY_S)
                continue
            if approvals.approver(row["id"], DIGEST_TOOL, args) is not True:
                continue  # not approved yet: the request is now listed for the recipient to decide
            try:
                provider_id = self._send(owner, row, adapter)
            except Transient as exc:
                # The provider may have accepted the message before the reply failed. Never resend on a
                # guess: the yes is spent and the outbox says the delivery is unknown.
                approvals.commit(row["id"], DIGEST_TOOL, args)
                self._close_row(row["id"], "failed", f"delivery unknown, not resent: {exc}")
            except (Permanent, Denied, NotifyError) as exc:
                approvals.release(row["id"], DIGEST_TOOL, args)
                self._close_row(row["id"], "failed", str(exc))
            else:
                approvals.commit(row["id"], DIGEST_TOOL, args)
                self._close_row(row["id"], "sent", provider_id=provider_id, now=now)
                sent += 1
        return sent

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
