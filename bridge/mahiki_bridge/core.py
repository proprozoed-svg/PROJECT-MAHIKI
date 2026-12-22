"""Core of the Mahiki agent bridge.

Four things live here, all in one SQLite file:

* agents   - registry of AI agents (threads) and their last heartbeat
* tasks    - shared goal/task board
* members  - which agent works on which task, with a role
* messages - append-only message log with per-agent read cursors

Each agent has its own token. Only its SHA-256 is stored, so the file does not give anybody's token away.

Liveness is heartbeat based: an agent is "live" when its last heartbeat is
no older than ``ttl`` seconds. Only live agents in state ``working`` count as
active for a task's thinking orb.

Standard library only, so it runs on the modest family server with no
installs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid

SCHEMA = "mahiki.bridge.v1"
ORB_SCHEMA = "mahiki.orb.v1"
DEFAULT_TTL = 90.0
MAX_BODY_BYTES = 8192
MAX_INBOX = 200
MESSAGES_PER_MINUTE = 120  # from one agent
MAX_KEPT_PER_SENDER = 2000  # an agent's own oldest messages make room for its new ones, never another agent's
MAX_TASKS = 5000  # agents can use nine tenths of these; the rest is kept for the family
MAX_TASKS_PER_AGENT = 100  # made by one agent and still on the board
CLOCK_SLACK_S = 5.0  # a heartbeat may be this far in the future; more means the clock was set back
AGENT_STATES = frozenset({"idle", "working", "waiting", "blocked", "done"})
ACTIVE_STATES = frozenset({"working"})
TASK_STATUSES = frozenset({"open", "in_progress", "blocked", "done", "cancelled"})
OPEN_STATUSES = frozenset({"open", "in_progress", "blocked"})
MESSAGE_KINDS = frozenset({"note", "request", "result", "status", "handoff"})

_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    capabilities TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'idle',
    activity TEXT NOT NULL DEFAULT '',
    last_heartbeat REAL,
    registered_at REAL NOT NULL,
    token_hash TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS members (
    task_id TEXT NOT NULL REFERENCES tasks(id),
    agent_id TEXT NOT NULL REFERENCES agents(id),
    role TEXT NOT NULL DEFAULT '',
    joined_at REAL NOT NULL,
    PRIMARY KEY (task_id, agent_id)
);
CREATE TABLE IF NOT EXISTS past_members (
    task_id TEXT NOT NULL REFERENCES tasks(id),
    agent_id TEXT NOT NULL REFERENCES agents(id),
    seq INTEGER NOT NULL,
    PRIMARY KEY (task_id, agent_id)
);
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    from_agent TEXT NOT NULL REFERENCES agents(id),
    to_agent TEXT REFERENCES agents(id),
    to_task TEXT REFERENCES tasks(id),
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_sender ON messages (from_agent, seq);
CREATE TABLE IF NOT EXISTS cursors (
    agent_id TEXT PRIMARY KEY REFERENCES agents(id),
    seq INTEGER NOT NULL
);
"""


class BridgeError(Exception):
    """An error with the HTTP status the server should answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _check_id(value, what: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise BridgeError(400, f"invalid {what}: use 1-64 letters, digits, '_', '.', ':' or '-'")
    return value


def _hidden(text: str, lines: bool) -> bool:
    """Does it hold characters that change how the text around them is shown: escape codes, line breaks,
    direction marks, zero-width ones? Joiners inside words of other scripts (Hindi, emoji) are normal text."""
    for i, ch in enumerate(text):
        if ch in "\u200c\u200d" and i and ord(text[i - 1]) > 127:
            continue
        if lines and ch in "\n\t":
            continue
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            return True
    return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _check_text(value, what: str, limit: int, required: bool = False, lines: bool = False) -> str:
    if value is None:
        if required:
            raise BridgeError(400, f"{what} is required")
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise BridgeError(400, f"{what} must be a string of at most {limit} characters")
    if required and not value.strip():
        raise BridgeError(400, f"{what} is required")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # half of a surrogate pair: it could be stored but never sent back
        raise BridgeError(400, f"{what} is not valid text") from None
    if _hidden(value, lines):
        raise BridgeError(400, f"{what} has control or invisible characters")
    return value


def _one_of(value, what: str, allowed: frozenset) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise BridgeError(400, f"{what} must be one of {sorted(allowed)}")
    return value


def _encode_body(body) -> str:
    """The message body as strict JSON, so whatever is stored can always be read back."""
    try:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        size = len(encoded.encode("utf-8"))
        json.loads(encoded)
    except (TypeError, ValueError, RecursionError):
        raise BridgeError(400, "body must be plain JSON: no NaN or Infinity, no broken text, not nested too deep") \
            from None
    if size > MAX_BODY_BYTES:
        raise BridgeError(413, f"body is larger than {MAX_BODY_BYTES} bytes")
    return encoded


class Bridge:
    """Thread-safe bridge over one SQLite database.

    ``clock`` and ``ttl`` are injectable so tests can control time.
    """

    def __init__(self, path: str = ":memory:", *, clock=time.time, ttl: float = DEFAULT_TTL):
        self._clock = clock
        self._ttl = float(ttl)
        self._lock = threading.RLock()
        if path != ":memory:":  # made before SQLite opens it, so it is never readable by other accounts
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            os.chmod(path, 0o600)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(_SCHEMA_SQL)
        for table, column in (("agents", "token_hash"), ("tasks", "created_by")):  # a file from before agent tokens
            if column not in [row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")]:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @property
    def ttl(self) -> float:
        return self._ttl

    # ------------------------------------------------------------ helpers
    def _now(self) -> float:
        return float(self._clock())

    def _execute(self, sql: str, args=()):
        return self._db.execute(sql, args)

    def _is_live(self, last_heartbeat, now: float) -> bool:
        return last_heartbeat is not None and -CLOCK_SLACK_S <= now - last_heartbeat <= self._ttl

    def _agent_dict(self, row, now: float) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "capabilities": json.loads(row["capabilities"]),
            "state": row["state"],
            "activity": row["activity"],
            "last_heartbeat": row["last_heartbeat"],
            "live": self._is_live(row["last_heartbeat"], now),
        }

    def _get_agent_row(self, agent_id: str):
        row = self._execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        if row is None:
            raise BridgeError(404, f"unknown agent: {agent_id}")
        return row

    def _get_task_row(self, task_id: str):
        row = self._execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise BridgeError(404, f"unknown task: {task_id}")
        return row

    def _message_dict(self, row) -> dict:
        if row["to_agent"] is not None:
            scope = "agent"
        elif row["to_task"] is not None:
            scope = "task"
        else:
            scope = "broadcast"
        return {
            "id": row["id"],
            "seq": row["seq"],
            "from_agent": row["from_agent"],
            "scope": scope,
            "to_agent": row["to_agent"],
            "to_task": row["to_task"],
            "kind": row["kind"],
            "body": json.loads(row["body"]),
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------ agents
    def register_agent(self, agent_id=None, name=None, role="", capabilities=()) -> dict:
        """Create or update an agent. Re-registering keeps its history."""
        agent_id = _check_id(agent_id, "agent id") if agent_id is not None else _new_id("ag")
        name = _check_text(name, "name", 100, required=True)
        role = _check_text(role, "role", 100)
        if not isinstance(capabilities, (list, tuple)) or len(capabilities) > 20:
            raise BridgeError(400, "capabilities must be a list of at most 20 strings")
        caps = [_check_text(c, "capability", 40, required=True) for c in capabilities]
        with self._lock:
            self._execute(
                """INSERT INTO agents (id, name, role, capabilities, registered_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       name = excluded.name,
                       role = excluded.role,
                       capabilities = excluded.capabilities""",
                (agent_id, name, role, json.dumps(caps), self._now()),
            )
            return self._agent_dict(self._get_agent_row(agent_id), self._now())

    def issue_token(self, agent_id: str, only_if_none: bool = False) -> str | None:
        """A new token for this agent, shown once. The one it had stops working. With only_if_none, an agent
        that has a token keeps it, and the answer is None."""
        _check_id(agent_id, "agent id")
        with self._lock:
            row = self._get_agent_row(agent_id)
            if only_if_none and row["token_hash"]:
                return None
            token = "agt_" + secrets.token_urlsafe(32)
            self._execute("UPDATE agents SET token_hash = ? WHERE id = ?", (_token_hash(token), agent_id))
            return token

    def agent_for_token(self, token: str) -> str | None:
        with self._lock:
            row = self._execute("SELECT id FROM agents WHERE token_hash = ?", (_token_hash(token),)).fetchone()
            return row["id"] if row else None

    def made_by(self, task_id: str) -> str | None:
        """The agent that made this task, or None when the family did."""
        with self._lock:
            return self._get_task_row(task_id)["created_by"]

    def is_member(self, task_id: str, agent_id: str) -> bool:
        with self._lock:
            return self._execute("SELECT 1 FROM members WHERE task_id = ? AND agent_id = ?",
                                 (task_id, agent_id)).fetchone() is not None

    def heartbeat(self, agent_id: str, state: str = "idle", activity: str = "") -> dict:
        """Record that the agent is alive and what it is doing right now."""
        _check_id(agent_id, "agent id")
        _one_of(state, "state", AGENT_STATES)
        activity = _check_text(activity, "activity", 200)
        with self._lock:
            now = self._now()
            cur = self._execute(
                "UPDATE agents SET state = ?, activity = ?, last_heartbeat = ? WHERE id = ?",
                (state, activity, now, agent_id),
            )
            if cur.rowcount == 0:
                raise BridgeError(404, f"unknown agent: {agent_id}")
            return self._agent_dict(self._get_agent_row(agent_id), now)

    def get_agent(self, agent_id: str) -> dict:
        with self._lock:
            return self._agent_dict(self._get_agent_row(agent_id), self._now())

    def list_agents(self) -> list[dict]:
        with self._lock:
            now = self._now()
            rows = self._execute("SELECT * FROM agents ORDER BY id").fetchall()
            return [self._agent_dict(r, now) for r in rows]

    # ------------------------------------------------------------ tasks
    def create_task(self, label=None, goal="", task_id=None, created_by=None) -> dict:
        task_id = _check_id(task_id, "task id") if task_id is not None else _new_id("tk")
        label = _check_text(label, "label", 120, required=True)
        goal = _check_text(goal, "goal", 2000, lines=True)
        with self._lock:
            now = self._now()
            room = MAX_TASKS if created_by is None else MAX_TASKS * 9 // 10
            if self._execute("SELECT COUNT(*) FROM tasks").fetchone()[0] >= room:
                raise BridgeError(507, f"the board holds {room} tasks, its limit; delete some")
            if created_by is not None and self._execute(
                    "SELECT COUNT(*) FROM tasks WHERE created_by = ?", (created_by,)).fetchone()[0] >= MAX_TASKS_PER_AGENT:
                raise BridgeError(429, f"at most {MAX_TASKS_PER_AGENT} tasks from one agent; delete finished ones")
            try:
                self._execute(
                    "INSERT INTO tasks (id, label, goal, status, created_at, updated_at, created_by)"
                    " VALUES (?, ?, ?, 'open', ?, ?, ?)",
                    (task_id, label, goal, now, now, created_by),
                )
            except sqlite3.IntegrityError:
                raise BridgeError(409, f"task already exists: {task_id}") from None
            return self.get_task(task_id)

    def get_task(self, task_id: str) -> dict:
        with self._lock:
            row = self._get_task_row(task_id)
            return self._task_dict(row)

    def _task_dict(self, row) -> dict:
        count = self._execute(
            "SELECT COUNT(*) FROM members WHERE task_id = ?", (row["id"],)
        ).fetchone()[0]
        return {
            "id": row["id"],
            "label": row["label"],
            "goal": row["goal"],
            "status": row["status"],
            "member_count": count,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_tasks(self, status: str | None = None) -> list[dict]:
        if status is not None:
            _one_of(status, "status", TASK_STATUSES)
        with self._lock:
            if status is None:
                rows = self._execute("SELECT * FROM tasks ORDER BY created_at, id").fetchall()
            else:
                rows = self._execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY created_at, id", (status,)
                ).fetchall()
            return [self._task_dict(r) for r in rows]

    def set_task_status(self, task_id: str, status) -> dict:
        _one_of(status, "status", TASK_STATUSES)
        with self._lock:
            self._get_task_row(task_id)
            self._execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                (status, self._now(), task_id),
            )
            return self.get_task(task_id)

    def delete_task(self, task_id: str, by: str | None = None) -> dict:
        """Remove a task with its members and its messages. With `by`, an agent's id, it is refused when another agent
        wrote in the task: a "stop" must not vanish unread."""
        with self._lock:
            self._get_task_row(task_id)
            self._execute("BEGIN IMMEDIATE")  # the check and the delete are one step, for other processes too
            try:
                if by is not None and self._execute("SELECT 1 FROM messages WHERE to_task = ? AND from_agent != ? LIMIT 1",
                                                    (task_id, by)).fetchone() is not None:
                    raise BridgeError(409, "other agents wrote in this task, so only the family token can delete it; "
                                           "set its status instead")
                for table, column in (("messages", "to_task"), ("members", "task_id"), ("past_members", "task_id"),
                                      ("tasks", "id")):
                    self._execute(f"DELETE FROM {table} WHERE {column} = ?", (task_id,))
                self._execute("COMMIT")
            except BaseException:
                self._execute("ROLLBACK")
                raise
            return {"deleted": task_id}

    def join_task(self, task_id: str, agent_id: str, role: str = "") -> dict:
        """Attach an agent to a task. Joining again just updates the role."""
        _check_id(task_id, "task id")
        _check_id(agent_id, "agent id")
        role = _check_text(role, "role", 100)
        with self._lock:
            self._get_task_row(task_id)
            self._get_agent_row(agent_id)
            self._execute(
                """INSERT INTO members (task_id, agent_id, role, joined_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(task_id, agent_id) DO UPDATE SET role = excluded.role""",
                (task_id, agent_id, role, self._now()),
            )
            self._execute("DELETE FROM past_members WHERE task_id = ? AND agent_id = ?", (task_id, agent_id))
            return self.orb(task_id)

    def leave_task(self, task_id: str, agent_id: str) -> dict:
        """The agent gets no new messages of the task. Those sent while it was a member stay in its inbox, so nobody can
        hide one from it by taking it out."""
        with self._lock:
            self._execute("BEGIN IMMEDIATE")
            try:
                if self._execute("DELETE FROM members WHERE task_id = ? AND agent_id = ?", (task_id, agent_id)).rowcount == 0:
                    raise BridgeError(404, "agent is not a member of this task")
                self._execute("INSERT OR REPLACE INTO past_members (task_id, agent_id, seq) "
                              "SELECT ?, ?, COALESCE(MAX(seq), 0) FROM messages", (task_id, agent_id))
                self._execute("COMMIT")
            except BaseException:
                self._execute("ROLLBACK")
                raise
            return self.orb(task_id)

    # ------------------------------------------------------------ messages
    def send_message(self, from_agent=None, body=None, kind="note",
                     to_agent=None, to_task=None) -> dict:
        """Send to one agent (to_agent), to a task's members (to_task), or to everyone."""
        _check_id(from_agent, "from_agent")
        _one_of(kind, "kind", MESSAGE_KINDS)
        if to_agent is not None and to_task is not None:
            raise BridgeError(400, "address one of to_agent or to_task, not both")
        if body is None:
            raise BridgeError(400, "body is required")
        encoded = _encode_body(body)
        with self._lock:
            self._get_agent_row(from_agent)
            if to_agent is not None:
                _check_id(to_agent, "to_agent")
                self._get_agent_row(to_agent)
            if to_task is not None:
                _check_id(to_task, "to_task")
                self._get_task_row(to_task)
            now = self._now()
            sent = self._execute("SELECT COUNT(*) FROM (SELECT created_at FROM messages WHERE from_agent = ? ORDER BY seq "
                                 "DESC LIMIT ?) WHERE created_at > ? AND created_at <= ?",
                                 (from_agent, MESSAGES_PER_MINUTE, now - 60, now + CLOCK_SLACK_S)).fetchone()[0]
            if sent >= MESSAGES_PER_MINUTE:
                raise BridgeError(429, f"at most {MESSAGES_PER_MINUTE} messages a minute from one agent")
            msg_id = _new_id("msg")
            cur = self._execute(
                """INSERT INTO messages (id, from_agent, to_agent, to_task, kind, body, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (msg_id, from_agent, to_agent, to_task, kind, encoded, now),
            )
            self._execute("DELETE FROM messages WHERE from_agent = ? AND seq <= (SELECT seq FROM messages WHERE "
                          "from_agent = ? ORDER BY seq DESC LIMIT 1 OFFSET ?)", (from_agent, from_agent, MAX_KEPT_PER_SENDER))
            row = self._execute("SELECT * FROM messages WHERE seq = ?", (cur.lastrowid,)).fetchone()
            return self._message_dict(row)

    def inbox(self, agent_id: str, limit: int = 50) -> dict:
        """Messages for this agent after its cursor, oldest first. Nothing is marked read
        until the agent calls ack()."""
        _check_id(agent_id, "agent id")
        if not isinstance(limit, int) or not 1 <= limit <= MAX_INBOX:
            raise BridgeError(400, f"limit must be between 1 and {MAX_INBOX}")
        with self._lock:
            self._get_agent_row(agent_id)
            cursor_row = self._execute(
                "SELECT seq FROM cursors WHERE agent_id = ?", (agent_id,)
            ).fetchone()
            cursor = cursor_row["seq"] if cursor_row else 0
            rows = self._execute(
                """SELECT * FROM messages
                   WHERE seq > ?
                     AND from_agent != ?
                     AND (
                          to_agent = ?
                       OR (to_agent IS NULL AND to_task IS NULL)
                       OR to_task IN (SELECT task_id FROM members WHERE agent_id = ?)
                       OR EXISTS (SELECT 1 FROM past_members p WHERE p.task_id = to_task AND p.agent_id = ?
                                  AND messages.seq <= p.seq)
                     )
                   ORDER BY seq LIMIT ?""",
                (cursor, agent_id, agent_id, agent_id, agent_id, limit),
            ).fetchall()
            return {
                "agent_id": agent_id,
                "cursor": cursor,
                "messages": [self._message_dict(r) for r in rows],
            }

    def ack(self, agent_id: str, seq) -> dict:
        """Mark messages up to and including ``seq`` as read. The cursor never moves back, and
        never past the newest message, so a wrong number cannot hide messages that are not sent yet."""
        _check_id(agent_id, "agent id")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise BridgeError(400, "seq must be a non-negative integer")
        with self._lock:
            self._get_agent_row(agent_id)
            seq = min(seq, self._execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0])
            self._execute(
                """INSERT INTO cursors (agent_id, seq) VALUES (?, ?)
                   ON CONFLICT(agent_id) DO UPDATE SET seq = MAX(seq, excluded.seq)""",
                (agent_id, seq),
            )
            row = self._execute("SELECT seq FROM cursors WHERE agent_id = ?", (agent_id,)).fetchone()
            return {"agent_id": agent_id, "cursor": row["seq"]}

    # ------------------------------------------------------------ orb feed
    def orb(self, task_id: str) -> dict:
        """Data for one task's thinking orb (schema mahiki.orb.v1). Visuals come later."""
        with self._lock:
            task = self._get_task_row(task_id)
            now = self._now()
            rows = self._execute(
                """SELECT a.*, m.role AS member_role
                   FROM members m JOIN agents a ON a.id = m.agent_id
                   WHERE m.task_id = ? ORDER BY a.id""",
                (task_id,),
            ).fetchall()
            agents = []
            active = 0
            live_members = 0
            for r in rows:
                live = self._is_live(r["last_heartbeat"], now)
                is_active = live and r["state"] in ACTIVE_STATES
                live_members += int(live)
                active += int(is_active)
                agents.append({
                    "agent_id": r["id"],
                    "name": r["name"],
                    "role": r["member_role"],
                    "state": r["state"],
                    "activity": r["activity"],
                    "live": live,
                    "active": is_active,
                    "last_heartbeat": r["last_heartbeat"],
                })
            return {
                "schema": ORB_SCHEMA,
                "task_id": task["id"],
                "label": task["label"],
                "status": task["status"],
                "busy": active > 0,
                "active_agent_count": active,
                "live_member_count": live_members,
                "member_count": len(rows),
                "agents": agents,
                "generated_at": now,
                "ttl_seconds": self._ttl,
            }

    def orbs(self, include_closed: bool = False) -> list[dict]:
        """Orb data for every open task (or every task if include_closed)."""
        with self._lock:
            rows = self._execute("SELECT id, status FROM tasks ORDER BY created_at, id").fetchall()
            ids = [r["id"] for r in rows if include_closed or r["status"] in OPEN_STATUSES]
            return [self.orb(task_id) for task_id in ids]
