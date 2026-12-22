"""Background task queue: a durable queue run by one worker in the server process.

What a task is: a short goal and a fixed list of steps (tool name and arguments), created by a
signed-in user. Nothing else can create a task: model output, file text and web text are data.

Rules (each one has a test in tests/test_background.py):
- Only a signed-in user creates a task, and only that user sees or changes it.
- Grants (the tools a task may use) are set once, at creation. No route or method changes them.
  Every step is checked against the grants again before it runs.
- Tier-3 tools always stop at needs_approval. An approval covers one exact action, once.
- Dry run logs what would happen and calls no tool.
- Each task has limits: steps, active seconds and retries per step.
- Kill switch: one flag, stored in the database. While it is on, the worker runs nothing, every
  active task is cancelled, and new tasks are refused. Only the command line can turn it off.
- Restart: queued and needs_approval tasks stay as they are. A task that was running goes back
  to queued, and the step that was in flight counts as one failed attempt.
- Cancelling wins: a step that finishes after its task was cancelled does not change the task.

Tasks run one at a time. The queue, log and approvals are in SQLite, so a restart loses nothing.
Stdlib only.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .dbcheck import refuse_planted
from .approvals import DEFAULT_NO_ANSWER_S, ActionChanged, HashRequired, action_hash, fingerprint
from .desktop import APP_RE, DesktopTools, set_deadline
from .egress import EgressPolicy
from .gateway import RISK_TIER, Denied, NeedsApproval, ToolGateway
from .limits import RateLimits
from .policy import PolicyEngine
from .credit import auto_ok, payment_handler
from .guardrails import default_hooks

ACTIVE = ("queued", "running", "needs_approval")
STATES = ("queued", "running", "needs_approval", "done", "failed", "cancelled")
MAX_GOAL = 200
MAX_PLAN = 50
MAX_PLAN_BYTES = 8_000
MAX_STEPS_CAP = 50
MAX_SECONDS_CAP = 3_600
MAX_RETRIES_CAP = 5
MAX_LOG_TEXT = 80
MAX_ACTIVE_TASKS = 20  # per user: queued, running or waiting for approval
MAX_STORED_TASKS = 500  # per user: finished tasks beyond this are dropped, oldest first
TICK_S = 0.5
LEASE_S = 30.0  # a running task is owned by one process; the lease is renewed while its step runs
TOP_KEYS = frozenset({"goal", "steps", "grants", "app_scope", "dry_run", "urgent", "max_steps", "max_seconds", "max_retries"})
MAX_APP_SCOPE = 20
MAX_IN_FLIGHT = 8  # step threads alive at once, across all users, zombies included: a cap on threads
MAX_ACTIVE_TOTAL = 500  # active tasks on the whole server
DEFAULT_NO_ANSWER_S = 300.0  # a pending approval with no answer is denied after this (env can change it)
MAX_SAME_IN_A_ROW = 3  # a plan with this many identical steps in a row is refused: it would only repeat
MAX_RESULT_CHARS = 4_000  # one step's result, stored as JSON text
MAX_RESULTS_CHARS = 16_000  # all results of one task together

SCHEMA = """
CREATE TABLE IF NOT EXISTS bg_tasks (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    goal TEXT NOT NULL,
    steps TEXT NOT NULL,
    grants TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '[]',
    results TEXT NOT NULL DEFAULT '[]',
    dry_run INTEGER NOT NULL,
    urgent INTEGER NOT NULL DEFAULT 0,
    max_steps INTEGER NOT NULL,
    max_seconds INTEGER NOT NULL,
    max_retries INTEGER NOT NULL,
    state TEXT NOT NULL,
    pos INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    steps_run INTEGER NOT NULL DEFAULT 0,
    active_s REAL NOT NULL DEFAULT 0,
    in_flight INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    pending TEXT,
    approval_state TEXT NOT NULL DEFAULT 'none',
    approved_fp TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bg_tasks_queue ON bg_tasks (state, created);
CREATE TABLE IF NOT EXISTS bg_log (
    task_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts REAL NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY (task_id, seq)
);
CREATE TABLE IF NOT EXISTS bg_kill (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    engaged INTEGER NOT NULL,
    changed REAL NOT NULL,
    by_whom TEXT NOT NULL
);
"""


class TaskError(ValueError):
    """A task request that is not allowed."""


class ApprovalExpired(TaskError):
    """The approval was not answered in time. The task is cancelled and the action never runs."""


def _int(body: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = body.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise TaskError(f"{key} must be a whole number from {low} to {high}")
    return value


def validate_new_task(body: object) -> dict[str, Any]:
    """Check a request to create a task. Returns the clean fields, or raises TaskError."""
    if not isinstance(body, dict):
        raise TaskError("expected an object")
    unknown = sorted(set(body) - TOP_KEYS)
    if unknown:
        raise TaskError(f"unknown field: {unknown[0]}")
    goal = body.get("goal")
    if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= MAX_GOAL:
        raise TaskError(f"goal must be text of 1 to {MAX_GOAL} characters")
    grants = body.get("grants", [])
    if not isinstance(grants, list) or not all(isinstance(g, str) for g in grants):
        raise TaskError("grants must be a list of tool names")
    for name in grants:
        if name not in RISK_TIER:
            raise TaskError(f"unknown tool: {name}")
    grants = sorted(set(grants))
    app_scope = body.get("app_scope", [])
    if not isinstance(app_scope, list) or len(app_scope) > MAX_APP_SCOPE or not all(
            isinstance(a, str) and APP_RE.fullmatch(a) for a in app_scope):
        raise TaskError(f"app_scope must be up to {MAX_APP_SCOPE} app names")
    app_scope = sorted(set(app_scope))
    steps = body.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_PLAN:
        raise TaskError(f"steps must be a list of 1 to {MAX_PLAN} steps")
    clean: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict) or set(step) - {"tool", "args"} or "tool" not in step:
            raise TaskError("each step needs a tool and optional args")
        tool, args = step["tool"], step.get("args", {})
        if tool not in RISK_TIER:
            raise TaskError(f"unknown tool: {tool}")
        if tool not in grants:
            raise TaskError(f"a step uses {tool}, which is not in the grants")
        if not isinstance(args, dict):
            raise TaskError("step args must be an object")
        if tool == "app.open" and set(args) != {"name"}:
            raise TaskError("app.open takes only a name")
        if tool == "app.open" and args.get("name") not in app_scope:
            raise TaskError(f"app.open uses {args.get('name')!r}, which is not in app_scope")
        clean.append({"tool": tool, "args": args})
    try:
        blob = json.dumps(clean)
    except (TypeError, ValueError):
        raise TaskError("step args must be plain JSON") from None
    if len(blob) > MAX_PLAN_BYTES:
        raise TaskError(f"steps are over {MAX_PLAN_BYTES} bytes")
    run = 1
    for before, after in zip(clean, clean[1:]):
        run = run + 1 if before == after else 1
        if run >= MAX_SAME_IN_A_ROW:
            raise TaskError(f"the same step appears {MAX_SAME_IN_A_ROW} times in a row; it is refused")
    dry_run = body.get("dry_run", True)  # on by default: a new task logs what it would do first
    if not isinstance(dry_run, bool):
        raise TaskError("dry_run must be true or false")
    urgent = body.get("urgent", False)  # an urgent task runs at critical too, within the model slot limit
    if not isinstance(urgent, bool):
        raise TaskError("urgent must be true or false")
    max_steps = _int(body, "max_steps", 10, 1, MAX_STEPS_CAP)
    if max_steps < len(clean):
        raise TaskError("max_steps is smaller than the number of steps")
    return {
        "goal": goal.strip(),
        "steps": clean,
        "grants": grants,
        "app_scope": app_scope,
        "dry_run": dry_run,
        "urgent": urgent,
        "max_steps": max_steps,
        "max_seconds": _int(body, "max_seconds", 300, 1, MAX_SECONDS_CAP),
        "max_retries": _int(body, "max_retries", 2, 0, MAX_RETRIES_CAP),
    }


def _boot_tag() -> str:
    """A tag for this boot of the machine. A pid is reused after a reboot, so the owner name carries this too."""
    try:
        raw = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return "noboot"  # no boot id here (Windows, macOS): liveness is checked by pid alone
    return raw.replace("-", "")[:16]


def _owner_parts(lease_owner: str | None) -> tuple[int | None, str | None]:
    """Owner names look like `pid-boot-uuid` (new) or `pid-uuid` (older). Returns (pid, boot) or (None, None)."""
    parts = (lease_owner or "").split("-")
    pid_text = parts[0]
    if not pid_text.isdigit() or int(pid_text) <= 0:
        return None, None
    boot = parts[1] if len(parts) >= 3 else None
    return int(pid_text), boot


def _pid_running(pid: int) -> bool:
    if os.name == "nt":  # os.kill(pid, 0) on Windows sends a Ctrl+C event, so ask the OS instead (not run here)
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _owner_alive(lease_owner: str | None) -> bool:
    """True when the lease names a process that is running on this machine, in this boot."""
    pid, boot = _owner_parts(lease_owner)
    if pid is None:
        return False
    if boot is not None and boot != _boot_tag() and _boot_tag() != "noboot":
        return False  # the pid belongs to an earlier boot, so its owner is gone
    return _pid_running(pid)


def _load_task_key(path: Path) -> bytes:
    """The signing key for task rows. Created once with owner-only permissions, then reused."""
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(os.urandom(32).hex().encode("ascii"))
    return bytes.fromhex(path.read_bytes().decode("ascii").strip())


class BackgroundStore:
    """All reads and writes go through one lock. Every method that reads a task takes the owner,
    and a task of another owner looks exactly like a task that does not exist."""

    def __init__(self, path: str | Path, clock=time.time, approval_ttl: int = DEFAULT_NO_ANSWER_S,
                 key_path: str | Path | None = None) -> None:
        self.clock = clock
        self.approval_ttl = approval_ttl  # a waiting approval unanswered this long is denied
        self._lock = threading.RLock()
        self._served: dict[str, int] = {}  # owner -> the turn number of their last step (fair scheduling)
        self._turn = 0
        self._key = _load_task_key(Path(key_path) if key_path else Path(path).with_name("task.key"))
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        refuse_planted(self.db, Path(path).name)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Databases made before the urgent flag: add the column once.
        if "urgent" not in {r[1] for r in self.db.execute("PRAGMA table_info(bg_tasks)")}:
            self.db.execute("ALTER TABLE bg_tasks ADD COLUMN urgent INTEGER NOT NULL DEFAULT 0")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(bg_tasks)")}
        if "approval_asked" not in cols:  # databases made before approval expiry existed
            self.db.execute("ALTER TABLE bg_tasks ADD COLUMN approval_asked REAL NOT NULL DEFAULT 0")
            self.db.commit()
        if "sig" not in cols:  # rows made before signing existed have no signature and will not run
            self.db.execute("ALTER TABLE bg_tasks ADD COLUMN sig TEXT")
            self.db.commit()
        self.db.execute("INSERT OR IGNORE INTO bg_kill (id, engaged, changed, by_whom) VALUES (1, 0, 0, '')")
        self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    # Listeners. They are called after the store's lock is released, so a slow or blocked listener never holds
    # up the queue, and an error in one never reaches it.
    # on_finish(owner, task_id): a task ended (done, failed or cancelled). Family alerts use it.
    on_finish: Callable[[str, str], Any] | None = None
    # on_urgent(owner, kind, key): "approval_needed", "kill_switch" or "kill_switch_idle".
    on_urgent: Callable[[str, str, str], Any] | None = None

    def _announce(self, *ended: tuple[str, str]) -> None:
        for owner, task_id in ended if self.on_finish is not None else ():
            with contextlib.suppress(Exception):
                self.on_finish(owner, task_id)

    def _urgent(self, owner: str, kind: str, key: str) -> None:
        if self.on_urgent is not None:
            with contextlib.suppress(Exception):
                self.on_urgent(owner, kind, key)

    # --- low-level ------------------------------------------------------

    def _log(self, task_id: str, event: str, detail: str = "") -> None:
        # One statement computes the next seq and inserts it, so two connections cannot pick the same number.
        self.db.execute(
            "INSERT INTO bg_log (task_id, seq, ts, event, detail)"
            " SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ? FROM bg_log WHERE task_id = ?",
            (task_id, self.clock(), event[:40], detail[:MAX_LOG_TEXT], task_id),
        )

    def _update_if(self, task_id: str, expected: tuple[str, ...], owner: str | None = None,
                   commit: bool = True, **fields: Any) -> bool:
        """Change a task only while it is still in one of the expected states."""
        allowed = {"state", "pos", "attempts", "steps_run", "active_s", "in_flight", "pending", "results",
                   "lease_owner", "lease_until", "approval_asked",
                   "approval_state", "approved_fp", "detail"}
        if set(fields) - allowed:
            raise ValueError("unknown column")
        sets = ", ".join(f"{k} = ?" for k in fields)
        marks = ", ".join("?" * len(expected))
        sql = f"UPDATE bg_tasks SET {sets}, updated = ? WHERE id = ? AND state IN ({marks})"
        args = [*fields.values(), self.clock(), task_id, *expected]
        if owner is not None:  # a worker may write only while it still holds the lease
            sql += " AND lease_owner = ?"
            args.append(owner)
        with self._lock:
            cur = self.db.execute(sql, args)
            if commit:
                self.db.commit()
            return cur.rowcount == 1

    def _row(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM bg_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def _view(self, row: dict[str, Any], with_log: bool) -> dict[str, Any]:
        steps = json.loads(row["steps"])
        view = {
            "id": row["id"],
            "goal": row["goal"],
            "state": row["state"],
            "detail": row["detail"],
            "dry_run": bool(row["dry_run"]),
            "urgent": bool(row["urgent"]),
            "grants": json.loads(row["grants"]),
            "app_scope": json.loads(row["scope"]),
            # Results are JSON text, so anything a window title or file says arrives as quoted data.
            "results": json.loads(row["results"]),
            "steps_total": len(steps),
            "steps_done": row["pos"],
            "steps_run": row["steps_run"],
            "attempts": row["attempts"],
            "limits": {"max_steps": row["max_steps"], "max_seconds": row["max_seconds"],
                       "max_retries": row["max_retries"]},
            "created": row["created"],
            "updated": row["updated"],
        }
        if row["state"] == "needs_approval" and row["pending"]:
            pending = json.loads(row["pending"])
            view["pending_approval"] = {"tool": pending["tool"], "action": pending["action"],
                                        # The owner sends this back to approve exactly the action shown.
                                        "action_hash": hashlib.sha256(str(pending["action"]).encode("utf-8")).hexdigest(),
                                        "expires_in": max(0, int(row["approval_asked"] + self.approval_ttl - self.clock()))}
        if with_log:
            logs = self.db.execute(
                "SELECT ts, event, detail FROM bg_log WHERE task_id = ? ORDER BY seq", (row["id"],)
            ).fetchall()
            view["log"] = [dict(r) for r in logs]
        return view

    # --- creating and reading (owner-scoped) ----------------------------

    def _signature(self, row: dict[str, Any]) -> str:
        """HMAC over the fields that decide what a task may do. The key is kept in its own file, not in the
        database, so a person who edits the database cannot produce a matching signature."""
        fields = [row["id"], row["owner"], row["goal"], row["steps"], row["grants"], row["scope"],
                  int(row["dry_run"]), row["max_steps"], row["max_seconds"], row["max_retries"], row["created"]]
        if row["urgent"]:  # added only when set, so tasks signed before the flag existed still check out
            fields.append("urgent")
        payload = json.dumps(fields)
        return hmac.new(self._key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def _seal(self, kind: str, task_id: str, *parts: str) -> str:
        """HMAC over one approval record, with the same key as the task signature. Without it, a person who
        can edit only the database could mark an action as approved, or change the text the owner is shown."""
        payload = json.dumps([kind, task_id, *parts])
        return hmac.new(self._key, payload.encode("utf-8"), hashlib.sha256).hexdigest()

    def signed_ok(self, row: dict[str, Any]) -> bool:
        sig = row.get("sig")
        return bool(sig) and hmac.compare_digest(sig, self._signature(row))

    def create(self, owner: str, fields: dict[str, Any], task_id: str | None = None) -> str:
        task_id = task_id or uuid.uuid4().hex
        now = self.clock()
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")  # write lock: the kill check and the insert see one state
            try:
                if self.kill_engaged():
                    raise TaskError("kill switch is on; no new tasks")
                self._insert_task(task_id, owner, fields, now)
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        return task_id

    def _insert_task(self, task_id: str, owner: str, fields: dict[str, Any], now: float) -> None:
        if True:
            active = self.db.execute(
                f"SELECT COUNT(*) FROM bg_tasks WHERE owner = ? AND state IN ({','.join('?' * len(ACTIVE))})",
                (owner, *ACTIVE)).fetchone()[0]
            if active >= MAX_ACTIVE_TASKS:
                raise TaskError(f"too many active tasks (max {MAX_ACTIVE_TASKS}); wait for some or stop them")
            everyone = self.db.execute(
                f"SELECT COUNT(*) FROM bg_tasks WHERE state IN ({','.join('?' * len(ACTIVE))})", ACTIVE).fetchone()[0]
            if everyone >= MAX_ACTIVE_TOTAL:
                raise TaskError(f"too many active tasks on this server (max {MAX_ACTIVE_TOTAL}); try again later")
            self._make_room(owner)
            self.db.execute(
                "INSERT INTO bg_tasks (id, owner, goal, steps, grants, scope, dry_run, urgent, max_steps, max_seconds,"
                " max_retries, state, created, updated, sig)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                (task_id, owner, fields["goal"], json.dumps(fields["steps"]), json.dumps(fields["grants"]),
                 json.dumps(fields["app_scope"]), int(fields["dry_run"]), int(fields.get("urgent", False)),
                 fields["max_steps"], fields["max_seconds"], fields["max_retries"],
                 now, now, self._signature({
                     "id": task_id, "owner": owner, "goal": fields["goal"], "steps": json.dumps(fields["steps"]),
                     "grants": json.dumps(fields["grants"]), "scope": json.dumps(fields["app_scope"]),
                     "dry_run": fields["dry_run"], "urgent": fields.get("urgent", False),
                     "max_steps": fields["max_steps"], "max_seconds": fields["max_seconds"],
                     "max_retries": fields["max_retries"], "created": now})),
            )
            self._log(task_id, "task_created", f"{len(fields['steps'])} steps")

    def _make_room(self, owner: str) -> None:
        """Keep at most MAX_STORED_TASKS per user: drop the oldest finished ones. Active tasks are never dropped."""
        total = self.db.execute("SELECT COUNT(*) FROM bg_tasks WHERE owner = ?", (owner,)).fetchone()[0]
        excess = total - MAX_STORED_TASKS + 1
        if excess <= 0:
            return
        ids = [r[0] for r in self.db.execute(
            f"SELECT id FROM bg_tasks WHERE owner = ? AND state NOT IN ({','.join('?' * len(ACTIVE))})"
            " ORDER BY created LIMIT ?", (owner, *ACTIVE, excess))]
        if len(ids) < excess:
            raise TaskError(f"too many stored tasks (max {MAX_STORED_TASKS}); none are finished to drop")
        for task_id in ids:
            self.db.execute("DELETE FROM bg_log WHERE task_id = ?", (task_id,))
            self.db.execute("DELETE FROM bg_tasks WHERE id = ?", (task_id,))

    def get(self, owner: str, task_id: str, with_log: bool = True) -> dict[str, Any] | None:
        with self._lock:
            row = self._row(task_id)
            if row is None or row["owner"] != owner:
                return None
            return self._view(row, with_log)

    def list(self, owner: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM bg_tasks WHERE owner = ? ORDER BY created DESC LIMIT ?", (owner, limit)
            ).fetchall()
            return [self._view(dict(r), False) for r in rows]

    def cancel(self, owner: str, task_id: str) -> bool:
        with self._lock:
            row = self._row(task_id)
            if row is None or row["owner"] != owner or row["state"] not in ACTIVE:
                return False
            detail = "cancelled by you"
            if row["state"] == "running":
                detail += "; the step in progress is not stopped part-way"
            self._update_if(task_id, ACTIVE, state="cancelled", detail=detail, pending=None, in_flight=0)
            self._log(task_id, "cancelled", "by you")
            self.db.commit()
        self._announce((owner, task_id))
        return True

    def decide(self, owner: str, task_id: str, approve: bool, expect_hash: str | None = None,
               require_hash: bool = False) -> bool:
        """Answer a pending approval. Approving allows the one exact action, once. With expect_hash,
        approving is refused (ActionChanged) unless the waiting action still hashes to it. A tier 2 or
        tier 3 approval must carry that hash (HashRequired)."""
        with self._lock:
            row = self._row(task_id)
            if row is None or row["owner"] != owner or row["state"] != "needs_approval":
                return False
            pending = json.loads(row["pending"])
            if approve and not hmac.compare_digest(
                    str(pending.get("seal")), self._seal("asked", task_id, pending["action"], pending["fp"])):
                raise ActionChanged("the waiting action was changed outside Mahiki; nothing was approved")
            if approve and require_hash and expect_hash is None and RISK_TIER.get(pending["tool"], 3) >= 2:
                raise HashRequired("this approval needs the action_hash of the action shown")
            if approve and self._expired(row):
                self._expire(task_id)
                self.db.commit()
                raise ApprovalExpired("the approval expired; the action did not run")
            if approve and expect_hash is not None and action_hash(pending["action"]) != expect_hash:
                raise ActionChanged("the action changed since it was shown; nothing was approved")
            if approve:
                self._update_if(task_id, ("needs_approval",), state="queued", approval_state="approved",
                                approved_fp=self._seal("approved", task_id, pending["fp"]),
                                detail="approved once")
                self._log(task_id, "approval_granted", "one exact action")
            else:
                self._update_if(task_id, ("needs_approval",), state="cancelled", pending=None,
                                detail="action denied")
                self._log(task_id, "approval_denied", "action denied")
            self.db.commit()
            return True

    def _expired(self, row: dict[str, Any]) -> bool:
        """No recorded asking time counts as expired: an approval of unknown age is never honoured."""
        return not row["approval_asked"] or self.clock() - row["approval_asked"] > self.approval_ttl

    def _expire(self, task_id: str) -> None:
        if self._update_if(task_id, ("needs_approval",), state="cancelled", pending=None, in_flight=0,
                           detail="approval expired; the action did not run"):
            self._log(task_id, "approval_expired", "denied: not answered in time")

    def approval_events(self, owner: str) -> dict[str, int]:
        """Counts of approval events on this owner's tasks only. Another owner's tasks never show here."""
        with self._lock:
            rows = self.db.execute(
                "SELECT l.event, COUNT(*) FROM bg_log l JOIN bg_tasks t ON t.id = l.task_id "
                "WHERE t.owner = ? AND l.event LIKE 'approval_%' GROUP BY l.event", (owner,)
            ).fetchall()
        return {event: int(n) for event, n in rows}

    def expire_approvals(self) -> list[tuple[str, str]]:
        """Deny every approval that has waited too long. Returns (owner, task id) for each one."""
        with self._lock:
            rows = self.db.execute("SELECT * FROM bg_tasks WHERE state = 'needs_approval'").fetchall()
            late = [(row["owner"], row["id"]) for row in rows if self._expired(row)]
            for _, task_id in late:
                self._expire(task_id)
            self.db.commit()
        self._announce(*late)
        return late

    def purge_owner(self, owner: str) -> int:
        """Remove every task row and log line of one user, for a deleted account. Returns the task count."""
        with self._lock:
            ids = [r[0] for r in self.db.execute("SELECT id FROM bg_tasks WHERE owner = ?", (owner,))]
            self.db.execute("DELETE FROM bg_log WHERE task_id IN (SELECT id FROM bg_tasks WHERE owner = ?)", (owner,))
            self.db.execute("DELETE FROM bg_tasks WHERE owner = ?", (owner,))
            self.db.commit()
            return len(ids)

    # --- worker side ----------------------------------------------------

    def queued_owners(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT DISTINCT owner FROM bg_tasks WHERE state = 'queued'")]

    def live_owners(self) -> list[str]:
        """Every owner with a task that is not finished, including ones waiting on an approval."""
        with self._lock:
            return [r[0] for r in self.db.execute(
                f"SELECT DISTINCT owner FROM bg_tasks WHERE state IN ({','.join('?' * len(ACTIVE))})", ACTIVE)]

    def next_queued(self, exclude: frozenset[str] = frozenset(), urgent_only: bool = False) -> dict[str, Any] | None:
        """The next queued task, round-robin by owner: the owner whose last step is oldest goes next,
        so one user's long queue cannot hold up everyone else. Skips users in `exclude`.
        urgent_only: only tasks marked urgent (used while the thermal limiter has paused the rest)."""
        with self._lock:
            wanted = "state = 'queued'" + (" AND urgent = 1" if urgent_only else "")
            sql = f"SELECT owner, MIN(created) AS first FROM bg_tasks WHERE {wanted}"
            args: list[str] = []
            if exclude:
                sql += f" AND owner NOT IN ({','.join('?' * len(exclude))})"
                args = sorted(exclude)
            owners = self.db.execute(sql + " GROUP BY owner", args).fetchall()
            if not owners:
                return None
            pick = min(owners, key=lambda r: (self._served.get(r["owner"], 0), r["first"]))
            row = self.db.execute(f"SELECT * FROM bg_tasks WHERE {wanted} AND owner = ? "
                                  "ORDER BY created LIMIT 1", (pick["owner"],)).fetchone()
            return dict(row) if row else None

    def note_turn(self, owner: str) -> None:
        with self._lock:
            self._turn += 1
            self._served[owner] = self._turn

    def mark_running(self, task_id: str, owner_id: str) -> bool:
        # The state change and its "step_started" line commit together, so a kill that lands between them
        # cannot leave a start line after the kill for a step that never ran.
        with self._lock:
            ok = self._update_if(task_id, ("queued",), commit=False, state="running", in_flight=1,
                                 lease_owner=owner_id, lease_until=self.clock() + LEASE_S)
            if ok:
                self._log(task_id, "step_started")
            self.db.commit()
        return ok

    def heartbeat(self, task_id: str, owner_id: str) -> None:
        """Renew the lease while our step runs. Only the owner of a running task can renew it."""
        with self._lock:
            self.db.execute("UPDATE bg_tasks SET lease_until = ? WHERE id = ? AND state = 'running' AND lease_owner = ?",
                            (self.clock() + LEASE_S, task_id, owner_id))
            self.db.commit()

    def is_running(self, task_id: str, owner: str | None = None) -> bool:
        """True while the task is running. With `owner`, also true only while that worker holds the lease,
        so a stale worker is told to stop."""
        with self._lock:
            row = self.db.execute("SELECT state, lease_owner FROM bg_tasks WHERE id = ?", (task_id,)).fetchone()
            if not (row and row["state"] == "running"):
                return False
            return owner is None or row["lease_owner"] == owner

    def active_owners(self) -> list[str]:
        with self._lock:
            return sorted({r[0] for r in self.db.execute(
                f"SELECT owner FROM bg_tasks WHERE state IN ({','.join('?' * len(ACTIVE))})", ACTIVE)})

    def stop_owner(self, owner: str) -> int:
        """Cancel every active task of one user. Other users' tasks are not touched."""
        with self._lock:
            ids = [r[0] for r in self.db.execute(
                f"SELECT id FROM bg_tasks WHERE owner = ? AND state IN ({','.join('?' * len(ACTIVE))})",
                (owner, *ACTIVE))]
            for task_id in ids:
                self._update_if(task_id, ACTIVE, state="cancelled", in_flight=0, pending=None,
                                detail="stopped by you")
                self._log(task_id, "cancelled", "stop: your tasks")
            self.db.commit()
        self._announce(*((owner, task_id) for task_id in ids))
        return len(ids)

    def step_done(self, task_id: str, elapsed: float, tool: str = "", value: object = None, *, owner: str) -> None:
        """A finished step. Ignored unless `owner` still holds the lease (a stale worker cannot advance a task)."""
        with self._lock:
            row = self._row(task_id)
            if row is None:
                return
            results = json.loads(row["results"])
            if value is not None:
                text = json.dumps(value, default=str, ensure_ascii=False)[:MAX_RESULT_CHARS]
                if sum(len(r["data"]) for r in results) + len(text) <= MAX_RESULTS_CHARS:
                    results.append({"step": row["pos"] + 1, "tool": tool, "data": text})
                else:
                    results.append({"step": row["pos"] + 1, "tool": tool, "data": "", "truncated": True})
            ok = self._update_if(
                task_id, ("running",), owner, state="queued", pos=row["pos"] + 1, steps_run=row["steps_run"] + 1,
                attempts=0, results=json.dumps(results),
                active_s=row["active_s"] + elapsed, in_flight=0, approval_state="none", approved_fp=None,
            )
            if not ok:
                self._log(task_id, "result_dropped", "task was cancelled during the step")
            else:
                self._log(task_id, "step_done", f"step {row['pos'] + 1} of {len(json.loads(row['steps']))}")
            self.db.commit()
        if ok and row["pos"] + 1 >= len(json.loads(row["steps"])):
            self.finish(task_id, "done", "all steps finished", owner=owner)

    def dry_step(self, task_id: str, tool: str, tier: int, needs_approval: bool, refusal: str | None = None) -> None:
        """Dry run: log the step and move on. No tool is called and no approval is asked for. `refusal` is
        the reason a real run would refuse this step, so the dry run shows it."""
        with self._lock:
            row = self._row(task_id)
            if row is None:
                return
            verb = "would wait for approval of" if needs_approval else "would run"
            if refusal:
                verb = f"would be refused ({refusal}):"
            ok = self._update_if(task_id, ("queued",), pos=row["pos"] + 1, steps_run=row["steps_run"] + 1)
            if ok:
                self._log(task_id, "dry_run", f"{verb} {tool} (tier {tier})")
            self.db.commit()
        if ok and row["pos"] + 1 >= len(json.loads(row["steps"])):
            self.finish(task_id, "done", "dry run finished; nothing was changed")

    def step_error(self, task_id: str, reason: str, max_retries: int, elapsed: float = 0.0, *, owner: str) -> None:
        """A try failed. Its time still counts toward max_seconds, which covers all tries of a step together."""
        with self._lock:
            row = self._row(task_id)
            if row is None:
                return
            attempts = row["attempts"] + 1
            active = row["active_s"] + elapsed
            if attempts > max_retries:
                self._update_if(task_id, ("running",), owner, active_s=active)
                self.finish(task_id, "failed", f"step failed after {attempts} tries", owner=owner)
                return
            if not self._update_if(task_id, ("running",), owner, state="queued", attempts=attempts, in_flight=0,
                                   active_s=active):
                self.db.commit()
                return  # the lease moved on: this stale result is ignored
            self._log(task_id, "step_retry", f"try {attempts + 1}: {reason}")
            self.db.commit()

    def finish(self, task_id: str, state: str, detail: str, owner: str | None = None) -> None:
        with self._lock:
            row = self._row(task_id)
            ok = self._update_if(task_id, ACTIVE, owner, state=state, detail=detail, in_flight=0, pending=None)
            if ok:
                self._log(task_id, f"task_{state}", detail)
            self.db.commit()
        if ok and row is not None:
            self._announce((row["owner"], task_id))

    def request_approval(self, task_id: str, tool: str, args: dict[str, Any], fp: str,
                         owner: str | None = None) -> None:
        action = f"{tool} {json.dumps(args, sort_keys=True, default=str)}"
        pending = json.dumps({"tool": tool, "action": action, "fp": fp,
                              "seal": self._seal("asked", task_id, action, fp)})
        with self._lock:
            row = self._row(task_id)
            ok = self._update_if(task_id, ("running",), owner, state="needs_approval", pending=pending, in_flight=0,
                                 approval_asked=self.clock(),
                                 detail="waiting for your approval of one action")
            if ok:
                self._log(task_id, "approval_requested", f"{tool} (tier {RISK_TIER[tool]})")
            self.db.commit()
        if ok and row is not None:
            self._urgent(row["owner"], "approval_needed", f"{task_id}:{fp}")

    def take_approval(self, task_id: str, fp: str) -> bool:
        """Reserve the approval for this exact action. It is spent only if the action succeeds."""
        return self._update_if(task_id, ("running",), approval_state="reserved") if self._matches(task_id, fp) else False

    def _matches(self, task_id: str, fp: str) -> bool:
        with self._lock:
            row = self._row(task_id)
            return bool(row and row["approval_state"] == "approved" and row["approved_fp"]
                        and hmac.compare_digest(row["approved_fp"], self._seal("approved", task_id, fp)))

    def commit_approval(self, task_id: str) -> None:
        with self._lock:
            if self._update_if(task_id, ("running", "queued", "needs_approval", "done", "failed"),
                               approval_state="none", approved_fp=None, pending=None):
                self._log(task_id, "approval_used", "action ran")
            self.db.commit()

    def release_approval(self, task_id: str) -> None:
        with self._lock:
            self._update_if(task_id, ("running",), approval_state="approved")
            self.db.commit()

    def recover(self, log_detail: str = "interrupted by restart") -> int:
        """Reclaim running tasks whose lease has expired, meaning their process stopped renewing it.
        A task another live process owns is never touched. A reclaimed step counts as one failed
        attempt, and any approval it held is dropped, so the action must be approved again."""
        count, ended = 0, []
        with self._lock:
            rows = self.db.execute("SELECT * FROM bg_tasks WHERE state = 'running'").fetchall()
            for row in rows:
                row = dict(row)
                pid, _boot = _owner_parts(row["lease_owner"])
                if pid is not None:
                    # The owner can be checked: a live process (this boot) keeps its task, whatever the clock says.
                    # A dead owner's task is reclaimed at once, without waiting for the lease.
                    if _owner_alive(row["lease_owner"]):
                        continue
                elif row["lease_until"] >= self.clock():
                    continue  # no pid to check (older or foreign owner name): only the lease can decide
                attempts = row["attempts"] + 1
                if attempts > row["max_retries"]:
                    self._update_if(row["id"], ("running",), state="failed", in_flight=0, lease_owner=None,
                                    detail="interrupted by restart; no retries left")
                    self._log(row["id"], "task_failed", log_detail)
                    ended.append((row["owner"], row["id"]))
                else:
                    self._update_if(row["id"], ("running",), state="queued", attempts=attempts, in_flight=0,
                                    lease_owner=None, approval_state="none", approved_fp=None, pending=None)
                    self._log(row["id"], "step_retry", log_detail)
                count += 1
            self.db.commit()
        self._announce(*ended)
        return count

    # --- kill switch ----------------------------------------------------

    def kill_engaged(self) -> bool:
        with self._lock:
            return bool(self.db.execute("SELECT engaged FROM bg_kill WHERE id = 1").fetchone()[0])

    def kill_status(self) -> dict[str, Any]:
        with self._lock:
            row = self.db.execute("SELECT engaged, changed, by_whom FROM bg_kill WHERE id = 1").fetchone()
            return {"engaged": bool(row["engaged"]), "changed": row["changed"], "by": row["by_whom"]}

    def set_kill(self, engaged: bool, by: str) -> int:
        """Turn the switch on or off. On: every active task is cancelled in the same transaction, which
        also keeps a create on another process out until this commits. Returns how many were cancelled."""
        ended: list[tuple[str, str]] = []
        with self._lock:
            for left in range(5, -1, -1):  # each try waits a few seconds: a busy server must not keep the switch out
                try:
                    self.db.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if not left or "locked" not in str(exc):
                        raise
            try:
                self.db.execute("UPDATE bg_kill SET engaged = ?, changed = ?, by_whom = ? WHERE id = 1",
                                (int(engaged), self.clock(), by[:64]))
                if engaged:
                    ended = [(r[0], r[1]) for r in self.db.execute(
                        f"SELECT owner, id FROM bg_tasks WHERE state IN ({','.join('?' * len(ACTIVE))})", ACTIVE)]
                    now = self.clock()
                    for _, task_id in ended:
                        self.db.execute(
                            "UPDATE bg_tasks SET state = 'cancelled', in_flight = 0, pending = NULL,"
                            " detail = 'kill switch is on', updated = ? WHERE id = ?", (now, task_id))
                        self._log(task_id, "cancelled", "kill switch")
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        if engaged:
            self._announce(*ended)
            key = f"kill:{self.clock()}"
            for owner in sorted({owner for owner, _ in ended}):
                self._urgent(owner, "kill_switch", key)
            if not ended:  # no task affected: the listener decides who hears about it (owner_contact)
                self._urgent("", "kill_switch_idle", key)
        return len(ended)


class BackgroundWorker:
    """Runs queued tasks. A step runs in its own thread and is supervised separately, so one user's slow
    step never holds up another user's task. Each user still runs one step at a time, and at most
    MAX_IN_FLIGHT steps run at once across all users. `workspaces` is the server's per-user registry."""

    def __init__(self, store: BackgroundStore, workspaces, clock=time.monotonic, desktop: DesktopTools | None = None,
                 pace=None, paused=None, gate=None) -> None:
        self.store = store
        self.workspaces = workspaces
        self.clock = clock
        self.pace = pace or (lambda: 0.0)  # thermal limiter: seconds to wait after each step
        self.paused = paused or (lambda: False)  # thermal limiter: True at critical, only urgent tasks run
        self.gate = gate  # thermal model gate: an urgent step at critical takes one slot while it runs
        self.desktop = desktop or DesktopTools()  # default: no backend, so desktop steps are refused
        self.owner_id = f"{os.getpid()}-{_boot_tag()}-{uuid.uuid4().hex}"  # pid and boot first: a live owner is not reclaimed
        self._locks: dict[str, threading.Lock] = {}  # one per user: that user's background steps run one at a time
        self._locks_guard = threading.Lock()
        self._engines: dict[str, PolicyEngine] = {}
        self._attempts: list[threading.Thread] = []  # step threads, alive or hung: they count against the cap
        self._attempts_guard = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Recovery is not run here: a CLI command that builds a Service must not touch a live server's tasks.
        # The server calls recover() once at start (see __main__ serve).

    def recover(self) -> int:
        return self.store.recover()

    def run_once(self, wait: bool = True) -> bool:
        """Start one step of the next queued task whose user is free. With wait=True (tests, the self-test)
        the step is finished before this returns. The background loop uses wait=False. Returns False when
        nothing was started. Server safe mode pauses everything. Quiet hours, or an invalid policy file,
        pause only that owner."""
        self._drop_deleted_owners()
        self._expire_approvals()
        self.store.recover()  # #55: a dead owner's task is reclaimed on every pass, not only in the loop
        if self.store.kill_engaged():
            self.desktop.stop_spawned()  # apps opened by this server are stopped while the switch is on
            return False
        if self.workspaces.safe_mode_engaged():
            return False
        if not wait and self._in_flight() >= MAX_IN_FLIGHT:
            return False  # hung step threads count too, so a pile of zombies cannot grow without limit
        urgent_only = self.paused()
        busy = frozenset(owner for owner, lock in list(self._locks.items()) if lock.locked())
        paused = frozenset(o for o in self.store.queued_owners() if o not in busy and self._owner_paused(o))
        row = self.store.next_queued(busy | paused, urgent_only=urgent_only)
        if row is None:
            return False
        if urgent_only:
            # Urgent work at critical runs to the end in this call, so its model slot is held for the whole step.
            gate = self.gate
            if gate is not None and not gate.acquire(timeout=1.0):
                return False  # all model slots busy: try again on the next pass
            try:
                self._run_step(row, wait=True)
            finally:
                if gate is not None:
                    gate.release()
            return True
        self._run_step(row, wait=wait)
        return True

    def _drop_deleted_owners(self) -> None:
        """An account deleted by the command line (a different process) leaves no tasks or memory here."""
        exists = getattr(self, "user_exists", None)
        if exists is None:
            return
        owners = set(self.store.queued_owners()) | set(self.store.live_owners()) | set(self.workspaces.known_owners())
        for owner in owners:
            if not exists(owner):
                self.store.purge_owner(owner)
                self.workspaces.forget(owner)

    def _expire_approvals(self) -> None:
        for owner, task_id in self.store.expire_approvals():
            try:
                journal = self.workspaces.journal_for(owner)
            except Exception:  # the account was deleted a moment ago: there is no journal to write to
                continue
            journal.append(owner, "approval_expired", task_id=task_id, decision="expired")

    def _in_flight(self) -> int:
        with self._attempts_guard:
            self._attempts = [t for t in self._attempts if t.is_alive()]
            return len(self._attempts)

    def _track(self, thread: threading.Thread) -> None:
        with self._attempts_guard:
            self._attempts.append(thread)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="mahiki-background", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    idle_hook = None  # set by the service: called on idle ticks (scheduled jobs)

    def _loop(self) -> None:
        next_recover = 0.0
        while not self._stop.is_set():
            if time.monotonic() >= next_recover:  # a lease that expired while this server runs is reclaimed too
                try:
                    self.store.recover()
                except Exception:
                    pass
                next_recover = time.monotonic() + LEASE_S
            try:
                ran = self.run_once(wait=False)
            except Exception:  # a crash in one step must not stop the worker; the task keeps its state
                ran = False
            if not ran:
                if self.idle_hook is not None:
                    try:
                        self.idle_hook()  # scheduled jobs such as the daily credit report
                    except Exception as exc:  # a failing job must not stop the worker; say so
                        import sys
                        print(f"scheduled job failed: {type(exc).__name__}", file=sys.stderr)
                self._stop.wait(TICK_S)
            elif self.pace() > 0:
                self._stop.wait(self.pace())

    def _run_step(self, row: dict[str, Any], wait: bool = True) -> None:
        task_id, owner = row["id"], row["owner"]
        if not self.store.signed_ok(row):  # checked before anything is done for this task
            self.store.finish(task_id, "failed", "task was changed outside the server; not run")
            return
        steps = json.loads(row["steps"])
        grants = frozenset(json.loads(row["grants"]))
        if row["pos"] >= len(steps):
            self.store.finish(task_id, "done", "all steps finished")
            return
        if row["steps_run"] >= row["max_steps"]:
            self.store.finish(task_id, "failed", "step limit reached")
            return
        if row["active_s"] >= row["max_seconds"]:
            self.store.finish(task_id, "failed", "time limit reached")
            return
        step = steps[row["pos"]]
        tool, args = step["tool"], step["args"]
        if tool not in grants:  # policy, not a transient failure: no retries
            self.store.finish(task_id, "failed", "refused: tool not granted")
            return
        self.store.note_turn(owner)  # dry and real steps alike take a turn in the round-robin
        if row["dry_run"]:
            refusal = self._dry_refusal(tool, args, grants, frozenset(json.loads(row["scope"])))
            self.store.dry_step(task_id, tool, RISK_TIER[tool], RISK_TIER[tool] == 3, refusal=refusal)
            return
        user_lock = self._user_lock(owner)
        if not user_lock.acquire(blocking=False):
            return  # a timed-out step of this user still holds the lock; the next pass tries again
        if not self.store.mark_running(task_id, self.owner_id):
            user_lock.release()
            return  # cancelled or changed since it was picked
        remaining = max(row["max_seconds"] - row["active_s"], 0.0)
        scope = frozenset(json.loads(row["scope"]))
        result: dict[str, str] = {"outcome": "error", "reason": "step did not finish"}
        # The step does not take the user's chat lock, so a slow or stuck step never makes chat wait.
        # Its own per-user lock above is released when the step really ends, even after a timeout.
        def attempt() -> None:
            try:
                folder = self.workspaces.ensure_folder(owner)  # refused once the account is deleted
                gateway = ToolGateway(
                    folder / "sandbox",
                    audit_path=folder / "audit.jsonl",
                    approver=lambda tid, name, a: self._approve(tid, name, a),
                    handlers=self._guard({**self.desktop.handlers(owner, self.workspaces.journal_for(owner), scope),
                                          "payment.intent": payment_handler(folder, on_low=getattr(self.workspaces, "on_low", None))},
                                         task_id, time.monotonic() + remaining),
                    auto_approve=lambda tool, args: auto_ok(folder, tool, args),
                    hooks=[*default_hooks(), self._still_running, self._scope_hook(scope)],
                    on_commit=lambda tid, name, a: self.store.commit_approval(tid),
                    on_release=lambda tid, name, a: self.store.release_approval(tid),
                    egress=EgressPolicy(folder),
                    limits=RateLimits(folder),
                    policy=self._engine(owner),  # the owner's policy.json, checked before any tier
                )
                gateway.stop_check = lambda: not self.store.is_running(task_id, self.owner_id)  # checked mid-action too
                gateway.file_lock = self.workspaces.file_lock(owner)  # the same lock chat uses
                # A real app.open waits for the owner's approval of the exact action. Dry run needs none.
                gateway.require_approval = frozenset() if self.desktop.dry_run else frozenset({"app.open"})
                try:
                    result["value"] = gateway.call(task_id, tool, args, grants)
                    result["outcome"] = "ok"
                except NeedsApproval:
                    result["outcome"] = "needs"  # request_approval already moved the task
                except Denied as exc:
                    result["outcome"], result["reason"] = "refused", str(exc)
            except Exception:
                result["outcome"], result["reason"] = "error", "step raised an error"
            finally:
                user_lock.release()

        worker = threading.Thread(target=attempt, name="mahiki-step", daemon=True)
        try:
            worker.start()
        except Exception:
            user_lock.release()
            raise
        self._track(worker)

        def supervise() -> None:
            self._supervise(task_id, tool, row, worker, result, remaining)

        if wait:
            supervise()
        else:
            threading.Thread(target=supervise, name="mahiki-supervise", daemon=True).start()

    def _supervise(self, task_id: str, tool: str, row: dict[str, Any], worker: threading.Thread,
                   result: dict[str, str], remaining: float) -> None:
        """Waits for one step within its time limit, renews the lease, and records the outcome.
        Every write names this process as owner, so a stale worker cannot move the task."""
        started = self.clock()
        deadline = started + remaining
        while worker.is_alive():
            left = deadline - self.clock()
            if left <= 0:
                break
            worker.join(min(LEASE_S / 3, left))
            if worker.is_alive():
                self.store.heartbeat(task_id, self.owner_id)
        if worker.is_alive():
            # A step cannot be killed part-way, so it is marked failed and not retried.
            self.store.finish(task_id, "failed", "time limit reached during a step; not retried", owner=self.owner_id)
            return
        elapsed = self.clock() - started
        outcome, reason = result["outcome"], result["reason"]
        if outcome == "ok":
            self.store.step_done(task_id, elapsed, tool, result.get("value"), owner=self.owner_id)
        elif outcome == "refused":
            self.store.finish(task_id, "failed", f"refused: {reason}", owner=self.owner_id)
        elif outcome == "error":
            self.store.step_error(task_id, reason, row["max_retries"], elapsed, owner=self.owner_id)

    def _dry_refusal(self, tool: str, args: dict[str, Any], grants: frozenset[str], scope: frozenset[str]) -> str | None:
        """What a real run would refuse for this step, so a dry run reports it. Same checks as the real run."""
        if tool not in grants:
            return "tool not granted"
        if tool == "app.open":
            name = args.get("name")
            if name not in scope:
                return "app not in this task's scope"
            if self.desktop.blocked_by(name) or (
                    isinstance(name, str) and self.desktop.blocked_by(*[
                        os.path.basename(a) for a in (self.desktop.backend.argv_for(name) or [])[:1]])):
                return "app is on the never-grant list"
            if self.desktop.backend.argv_for(name) is None:
                return "app is not in desktop.json"
        return None

    def _engine(self, owner: str) -> PolicyEngine:
        """One policy engine per owner, kept for the life of the worker, so a change of quiet state is
        journaled once and not on every pass."""
        with self._locks_guard:
            engine = self._engines.get(owner)
            if engine is None:
                engine = PolicyEngine(self.workspaces.root / owner, self.workspaces.journal_for(owner), owner,
                                      server_safe=self.workspaces.safe_mode_engaged)
                self._engines[owner] = engine
            return engine

    def _owner_paused(self, owner: str) -> bool:
        """Quiet hours, an invalid policy, or a deleted account: this owner's steps do not run."""
        try:
            return self._engine(owner).quiet_now()
        except Exception:  # fail closed: if the owner's policy cannot be read, their steps do not run
            return True

    def _user_lock(self, owner: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(owner, threading.Lock())

    @staticmethod
    def _scope_hook(scope: frozenset[str]):
        """Refuses an app.open outside the task's scope before anyone is asked for an approval."""
        def hook(task_id: str, tool: str, args: dict[str, Any]) -> str | None:
            if tool == "app.open" and args.get("name") not in scope:
                return "app is not in this task's scope"
            return None
        return hook

    def _still_running(self, task_id: str, tool: str, args: dict[str, Any]) -> str | None:
        """Cooperative cancel check: runs before each action. A cancel that arrived earlier stops the step here."""
        return None if self.store.is_running(task_id, self.owner_id) else "task was cancelled before this step ran"

    def _guard(self, handlers: dict[str, Any], task_id: str, deadline: float | None = None) -> dict[str, Any]:
        """Each desktop handler re-checks, right before it acts, that the task is still running under this
        worker. A kill, cancel or timeout that lands after the approval was taken stops the action here."""
        def wrap(handler):
            def guarded(args):
                if not self.store.is_running(task_id, self.owner_id) or self.store.kill_engaged():
                    raise Denied("task was stopped before this action ran")
                set_deadline(deadline)  # #25: a backend call inside this handler is stopped at the step's deadline
                return handler(args)
            return guarded
        return {name: wrap(fn) for name, fn in handlers.items()}

    def _approve(self, task_id: str, tool: str, args: dict[str, Any]) -> bool:
        # The approval covers what will really run: for app.open, the argv from desktop.json, not the nickname.
        # The task id is part of it, so an approval given to one task never covers another.
        shown = self.desktop.shown_args(tool, args)
        fp = fingerprint(tool, shown, task_id)
        if self.store.take_approval(task_id, fp):
            return True
        self.store.request_approval(task_id, tool, shown, fp, owner=self.owner_id)
        return False
