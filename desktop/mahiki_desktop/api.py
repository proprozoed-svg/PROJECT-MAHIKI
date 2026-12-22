"""The one interface the UI uses to reach Mahiki.

Two implementations:
- MockApi: in memory, scripted. Used by tests and by `--mock` for UI work with no backend.
- HttpApi: talks to the Mahiki server over HTTP, using the routes in docs/API.md (API v1, on
  claude/backend-users). Only this file talks HTTP.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from .urls import check_url


class ApiError(Exception):
    """Raised when the backend cannot be reached or answers with an error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


SERVER_TOO_OLD = ("This server is too old to show the audit summary. "
                  "Update the Mahiki server to a version that has GET /api/v1/audit/summary.")


@dataclass
class AuditSummary:
    """GET /api/v1/audit/summary, as documented in docs/API.md (PR #16). Missing fields stay None or empty."""

    tools: tuple[tuple[str, int], ...] = ()  # (tool name, count), most used first
    approvals: dict[str, int] = field(default_factory=dict)  # asked, approved, denied
    denials: int | None = None
    egress_hosts: tuple[str, ...] = ()  # host names only, allowed or refused
    limit_refusals: int | None = None
    chain_ok: bool | None = None
    safe_mode: bool | None = None  # additive field in PR #16; None when the server does not report it


@dataclass(frozen=True)
class Policy:
    """GET /api/v1/policy (PR #16): this user's own rules in plain words. Read only."""

    state: str  # ok | none | invalid | unknown (a state this app does not know)
    rules: tuple[str, ...] = ()
    problem: str | None = None  # set only when the file is invalid


def policy_from_json(d: dict[str, Any]) -> Policy:
    state = d.get("state")
    state = state if state in ("ok", "none", "invalid") else "unknown"
    rules = tuple(r for r in d.get("rules", []) if isinstance(r, str)) if isinstance(d.get("rules"), list) else ()
    problem = d.get("problem") if isinstance(d.get("problem"), str) else None
    return Policy(state=state, rules=rules, problem=problem)


def _count(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def audit_from_json(d: dict[str, Any]) -> AuditSummary:
    tools = d.get("tools") if isinstance(d.get("tools"), list) else []
    tool_counts = tuple((str(t.get("name", "")), _count(t.get("count")) or 0)
                        for t in tools if isinstance(t, dict) and _count(t.get("count")) is not None)
    hosts = d.get("egress_hosts") if isinstance(d.get("egress_hosts"), list) else []
    host_names = tuple(str(h) for h in hosts if isinstance(h, str))
    raw = d.get("approvals")
    approvals = {str(k): v for k, v in raw.items() if _count(v) is not None} if isinstance(raw, dict) else {}
    chain = d.get("chain_ok")
    safe = d.get("safe_mode")
    return AuditSummary(tools=tool_counts, approvals=approvals,
                        denials=_count(d.get("denials")), egress_hosts=host_names,
                        limit_refusals=_count(d.get("limit_refusals")),
                        chain_ok=chain if isinstance(chain, bool) else None,
                        safe_mode=safe if isinstance(safe, bool) else None)


@dataclass(frozen=True)
class Reply:
    task_id: str
    specialist: str
    state: str  # done | failed | rejected
    text: str
    checks: tuple[str, ...] = ()
    plan: tuple[str, ...] = ()
    conversation_id: str = ""


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str


@dataclass(frozen=True)
class ChatLine:
    role: str  # "You" for the user, otherwise the specialist name
    text: str


@dataclass(frozen=True)
class ModelStatus:
    name: str
    installed: bool | None  # None when Ollama does not answer
    pull: str  # the exact download command, or "" when nothing is needed


@dataclass(frozen=True)
class ServerStatus:
    server_up: bool
    ollama_reachable: bool | None  # None when no local model is configured
    models: tuple[ModelStatus, ...]
    version: str | None = None  # the server's version string, when the server reports one
    safe_mode: bool = False  # true while the owner's server-wide safe mode is on
    heat: str = ""  # the thermal limiter's level: normal, warm, hot or critical; "" when not reported


# Prepaid credit, read only: GET /api/v1/credit (PR #16). Amounts are in paise (1/100 of a rupee).
@dataclass(frozen=True)
class CreditEntry:
    seq: int
    ts: str
    kind: str
    amount_paise: int
    ref: str
    note: str


@dataclass(frozen=True)
class CreditPayment:
    id: str
    kind: str
    method: str
    amount_paise: int
    merchant: str
    state: str
    cost_paise: int | None
    refund_state: str
    reason: str
    deadline: str


@dataclass(frozen=True)
class CreditView:
    currency: str = "INR"
    balance_paise: int = 0  # what can be spent now: the ledger total minus open holds
    holds_paise: int = 0
    low: bool = False  # the balance is under the owner's low-balance line
    frozen: bool = False  # the server stopped new spends after a failed balance check
    invariant_ok: bool | None = None  # None when the server does not say
    chain_ok: bool | None = None
    stuck: int = 0  # payments waiting too long for an answer
    entries: tuple[CreditEntry, ...] = ()  # newest first
    payments: tuple[CreditPayment, ...] = ()


HEAT_LEVELS = ("normal", "warm", "hot", "critical")


def _heat_level(thermal: Any) -> str:
    """Only a level the limiter is actually using counts; a disabled or missing limiter shows nothing."""
    if not isinstance(thermal, dict) or thermal.get("enabled") is not True:
        return ""
    level = thermal.get("level")
    return level if level in HEAT_LEVELS else ""


def _int_or(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def credit_from_json(d: dict[str, Any]) -> CreditView:
    entries = tuple(CreditEntry(_int_or(e.get("seq")), str(e.get("ts", "")), str(e.get("kind", "")),
                                _int_or(e.get("amount_paise")), str(e.get("ref", "")), str(e.get("note", "")))
                    for e in d.get("entries", []) if isinstance(e, dict))
    payments = tuple(CreditPayment(str(p.get("id", "")), str(p.get("kind", "")), str(p.get("method", "")),
                                   _int_or(p.get("amount")), str(p.get("merchant", "")), str(p.get("state", "")),
                                   None if p.get("cost") is None else _int_or(p.get("cost")),
                                   str(p.get("refund_state", "")), str(p.get("reason", "")),
                                   str(p.get("deadline", "")))
                     for p in d.get("payments", []) if isinstance(p, dict))
    return CreditView(str(d.get("currency", "INR")), _int_or(d.get("balance_paise")),
                      _int_or(d.get("holds_open_paise")), d.get("low") is True, d.get("frozen") is True,
                      _flag(d.get("invariant_ok")), _flag(d.get("chain_ok")), _int_or(d.get("stuck")),
                      entries, payments)


NOTIFY_NO_ROUTE = ("This server does not share notification settings yet. The owner sets them on the server with: "
                   "python3 -m mahiki notify contact.")


@dataclass(frozen=True)
class NotifyContact:
    """One family member's alert settings, read only. The server sends only the last four digits of the phone."""
    name: str
    enabled: bool
    channel: str  # "sms" or "whatsapp"
    phone_tail: str  # last four digits, or "" when no phone is set
    language: str  # "en" or "hi"
    quiet_start: str  # HH:MM, or "" when there are no quiet hours
    quiet_end: str
    calls: bool  # voice calls for urgent events
    calls_respect_quiet: bool


TASK_STATES = ("queued", "running", "needs_approval", "done", "failed", "cancelled")
ACTIVE_STATES = ("queued", "running", "needs_approval")


@dataclass(frozen=True)
class TaskLogLine:
    time: str
    event: str
    detail: str


@dataclass(frozen=True)
class Task:
    id: str
    goal: str
    state: str
    dry_run: bool
    grants: tuple[str, ...] = ()
    pending_approval: str = ""  # the exact action, when the state is needs_approval
    log: tuple[TaskLogLine, ...] = ()


@dataclass(frozen=True)
class KillSwitch:
    engaged: bool
    changed: str = ""
    by: str = ""


@dataclass(frozen=True)
class PlanStep:
    text: str
    status: str  # pending | running | done | failed | skipped


@dataclass(frozen=True)
class Fact:
    id: int
    text: str
    source: str


@dataclass(frozen=True)
class Approval:
    id: int
    task_id: str
    tool: str
    tier: int
    action: str  # the exact action, shown to the user before Approve or Deny
    expires_in: int | None = None  # whole seconds until the server denies it for no answer; None if not reported


class MahikiApi(Protocol):
    def login(self, name: str, key: str) -> bool: ...
    def logout(self) -> None: ...
    def status(self) -> ServerStatus: ...
    def list_tasks(self) -> list[Task]: ...
    def get_task(self, task_id: str) -> Task: ...
    def create_task(self, goal: str, steps: list[dict[str, Any]], grants: list[str], dry_run: bool) -> Task: ...
    def cancel_task(self, task_id: str) -> bool: ...
    def decide_task(self, task_id: str, approve: bool, key: str = "", shown_hash: str = "") -> bool: ...
    def set_device_key(self, device_key: str) -> None: ...
    def set_entry_passphrase(self, passphrase: str) -> None: ...
    def kill_switch(self) -> KillSwitch: ...
    def stop_my_tasks(self) -> int: ...
    def chat(self, message: str, conversation_id: str = "") -> Reply: ...
    def list_conversations(self) -> list[Conversation]: ...
    def new_conversation(self) -> str: ...
    def open_conversation(self, conversation_id: str) -> list[ChatLine]: ...
    def delete_conversation(self, conversation_id: str) -> bool: ...
    def facts(self) -> list[Fact]: ...
    def forget(self, fact_id: int) -> bool: ...
    def pending(self) -> list[Approval]: ...
    def decide(self, approval_id: int, approve: bool, key: str = "", shown_hash: str = "") -> bool: ...
    def plan(self, task_id: str) -> list[PlanStep]: ...
    def get_rules(self) -> str: ...
    def set_rules(self, rules: str) -> None: ...


_STATUS_PREFIX = re.compile(r"^\[(pending|running|done|failed|skipped)\]\s*")


def parse_plan_line(line: str) -> PlanStep:
    """'[done] Run checks' -> PlanStep('Run checks', 'done'). No prefix means pending."""
    match = _STATUS_PREFIX.match(line)
    if not match:
        return PlanStep(line.strip(), "pending")
    return PlanStep(line[match.end():].strip(), match.group(1))


    def audit_summary(self) -> AuditSummary: ...
    def policy(self) -> Policy: ...
    def credit(self) -> CreditView: ...
    def notify_contacts(self) -> list[NotifyContact]: ...


class MockApi:
    """Scripted backend for tests and UI work. Keeps everything in memory."""

    def __init__(self) -> None:
        self._facts: list[Fact] = [
            Fact(1, "Prefers short answers with bullet points", "user"),
            Fact(2, "Exam is in March", "user"),
        ]
        self._next_fact = 3
        self._approvals: list[Approval] = []
        self._next_approval = 1
        self._plans: dict[str, list[PlanStep]] = {}
        self._task_counter = 0
        self._rules = ""
        self._convs: dict[str, dict] = {}  # id -> {"title": str, "lines": list[ChatLine]}
        self._conv_counter = 0
        self._current = ""

    def login(self, name: str, key: str) -> bool:
        return bool(name.strip()) and bool(key)  # the mock accepts any key; the real server checks it

    def logout(self) -> None:
        return None

    def status(self) -> ServerStatus:
        return ServerStatus(True, True, tuple(ModelStatus(m, True, "") for m in ("qwen3.5:9b", "qwen2.5-coder:7b", "phi4-mini")))

    # tasks: an in-memory copy of the documented rules, for tests and mock mode
    def _ensure_tasks(self) -> None:
        if not hasattr(self, "_tasks"):
            self._tasks: dict[str, dict] = {}
            self._task_counter = 0
            self._kill = KillSwitch(False)

    def list_tasks(self) -> list[Task]:
        self._ensure_tasks()
        return [self._as_task(t) for t in reversed(list(self._tasks.values()))]

    def get_task(self, task_id: str) -> Task:
        self._ensure_tasks()
        if task_id not in self._tasks:
            raise ApiError("not found", status=404)
        return self._as_task(self._tasks[task_id])

    def create_task(self, goal: str, steps: list[dict[str, Any]], grants: list[str], dry_run: bool) -> Task:
        self._ensure_tasks()
        if self._kill.engaged:
            raise ApiError("Stopped: new tasks cannot start until the kill switch is released on this computer.", status=409)
        if not goal.strip() or len(goal) > 200:
            raise ApiError("goal must be 1 to 200 characters", status=400)
        if not steps:
            raise ApiError("a task needs at least one step", status=400)
        self._task_counter += 1
        tid = f"task{self._task_counter:04d}"
        log = [TaskLogLine("now", "created", "dry run: each step is only logged" if dry_run else "live run")]
        state = "done"
        pending = ""
        for step in steps:
            tool = str(step.get("tool", ""))
            if tool not in grants:
                raise ApiError(f"tool {tool} is not in grants", status=400)
            if tool == "fs.delete" and not dry_run:
                state, pending = "needs_approval", f"{tool} {step.get('args', {})}"
                log.append(TaskLogLine("now", "needs_approval", pending))
                break
            log.append(TaskLogLine("now", "would_run" if dry_run else "ran", tool))
        self._tasks[tid] = {"id": tid, "goal": goal, "state": state, "dry_run": dry_run,
                            "grants": tuple(grants), "pending": pending, "log": log}
        return self._as_task(self._tasks[tid])

    def cancel_task(self, task_id: str) -> bool:
        self._ensure_tasks()
        t = self._tasks.get(task_id)
        if t is None or t["state"] not in ACTIVE_STATES:
            return False
        t["state"] = "cancelled"
        t["log"].append(TaskLogLine("now", "cancelled", "cancelled by you"))
        return True

    def set_device_key(self, device_key: str) -> None:
        return None  # the mock needs no device

    def set_entry_passphrase(self, passphrase: str) -> None:
        return None

    def decide_task(self, task_id: str, approve: bool, key: str = "", shown_hash: str = "") -> bool:
        if approve and not key:  # the mock refuses an approval without the user's key, like the server
            return False
        self._ensure_tasks()
        t = self._tasks.get(task_id)
        if t is None or t["state"] != "needs_approval":
            return False
        if approve and shown_hash != action_hash(t["pending"]):  # the action changed: nothing runs
            return False
        if approve:
            t["state"] = "done"
            t["log"].append(TaskLogLine("now", "approved", t["pending"]))
        else:
            t["state"] = "cancelled"
            t["log"].append(TaskLogLine("now", "denied", t["pending"]))
        return True

    def kill_switch(self) -> KillSwitch:
        self._ensure_tasks()
        return self._kill

    def stop_my_tasks(self) -> int:
        self._ensure_tasks()
        stopped = 0
        for t in self._tasks.values():
            if t["state"] in ACTIVE_STATES:
                t["state"] = "cancelled"
                t["log"].append(TaskLogLine("now", "stopped", "stopped by you"))
                stopped += 1
        return stopped

    @staticmethod
    def _as_task(t: dict) -> Task:
        return Task(t["id"], t["goal"], t["state"], t["dry_run"], t["grants"], t["pending"], tuple(t["log"]))

    def new_conversation(self) -> str:
        self._conv_counter += 1
        cid = f"c{self._conv_counter:04d}"
        self._convs[cid] = {"title": "New chat", "lines": []}
        self._current = cid
        return cid

    def list_conversations(self) -> list[Conversation]:
        return [Conversation(cid, conv["title"]) for cid, conv in reversed(list(self._convs.items()))]

    def open_conversation(self, conversation_id: str) -> list[ChatLine]:
        conv = self._convs.get(conversation_id)
        if conv is None:
            raise ApiError("not found", status=404)
        self._current = conversation_id
        return list(conv["lines"])

    def delete_conversation(self, conversation_id: str) -> bool:
        if conversation_id not in self._convs:
            return False
        del self._convs[conversation_id]
        if self._current == conversation_id:
            self._current = ""
        return True

    def chat(self, message: str, conversation_id: str = "") -> Reply:
        reply = self._reply(message)
        text = message.strip()
        if not text:
            return reply
        cid = conversation_id or self._current or self.new_conversation()
        conv = self._convs.get(cid)
        if conv is None:
            raise ApiError("not found", status=404)
        conv["lines"].append(ChatLine("You", text))
        conv["lines"].append(ChatLine(speaker(reply.specialist), reply.text))
        if conv["title"] == "New chat":
            conv["title"] = text[:40]
        self._current = cid
        return replace(reply, conversation_id=cid)

    def _reply(self, message: str) -> Reply:
        text = message.strip()
        if not text:
            return Reply("", "", "rejected", "Say something and I will help.")
        if text.lower().startswith("remember "):
            fact_text = text[len("remember "):].strip()
            self._facts.append(Fact(self._next_fact, fact_text, "user"))
            self._next_fact += 1
            return Reply("", "", "done", f"Saved: {fact_text}")
        self._task_counter += 1
        task_id = f"{self._task_counter:032x}"
        steps = ("Read the request", "Draft the answer", "Apply writes", "Run checks", "Reply")
        self._plans[task_id] = [PlanStep(s, "done") for s in steps]
        if "write" in text.lower():
            self._approvals.append(Approval(
                self._next_approval, task_id, "fs.write", 3,
                "write notes/todo.md (12 bytes) inside the sandbox", expires_in=300,
            ))
            self._next_approval += 1
            self._plans[task_id][2] = PlanStep("Apply writes", "pending")
            return Reply(task_id, "coder", "done", "Waiting for your approval before I write the file.",
                         checks=("py_compile ok",), plan=tuple(f"[{s.status}] {s.text}" for s in self._plans[task_id]))
        return Reply(task_id, "study", "done", f"Mock answer to: {text}",
                     checks=("claims within limits",), plan=tuple(f"[{s.status}] {s.text}" for s in self._plans[task_id]))

    def facts(self) -> list[Fact]:
        return list(self._facts)

    def forget(self, fact_id: int) -> bool:
        before = len(self._facts)
        self._facts = [f for f in self._facts if f.id != fact_id]
        return len(self._facts) < before

    def pending(self) -> list[Approval]:
        return [a for a in self._approvals if a.tier >= 3]

    def decide(self, approval_id: int, approve: bool, key: str = "", shown_hash: str = "") -> bool:
        if approve and not key:  # the mock refuses an approval without the user's key, like the server
            return False
        if approve and any(a.id == approval_id and shown_hash != action_hash(a.action) for a in self._approvals):
            return False  # the action changed since it was shown: nothing runs
        before = len(self._approvals)
        self._approvals = [a for a in self._approvals if a.id != approval_id]
        return len(self._approvals) < before

    def plan(self, task_id: str) -> list[PlanStep]:
        return list(self._plans.get(task_id, []))

    def get_rules(self) -> str:
        return self._rules

    def set_rules(self, rules: str) -> None:
        if len(rules.splitlines()) > 200:
            raise ApiError("rules can be at most 200 lines")
        self._rules = rules


    def audit_summary(self) -> AuditSummary:
        return AuditSummary(tools=(("fs.read", 3), ("fs.write", 1)), approvals={"asked": 2, "approved": 1, "denied": 1},
                            denials=1, egress_hosts=("api.example.com",), limit_refusals=0, chain_ok=True,
                            safe_mode=False)

    def notify_contacts(self) -> list[NotifyContact]:  # sample family for mock mode and screenshots only
        return [NotifyContact("Asha", True, "whatsapp", "4321", "hi", "22:00", "07:00", True, True),
                NotifyContact("Ravi", True, "sms", "0987", "en", "", "", False, False)]

    def credit(self) -> CreditView:  # sample numbers for mock mode and screenshots, never real money
        return CreditView(balance_paise=45000, holds_paise=5000, low=False, frozen=False,
                          invariant_ok=True, chain_ok=True, stuck=0,
                          entries=(CreditEntry(2, "2026-12-21T09:00:00Z", "topup", 50000, "", "sample"),),
                          payments=(CreditPayment("p1", "order", "cod", 5000, "Sample shop", "confirmed",
                                                  None, "", "", ""),))

    def policy(self) -> Policy:
        return Policy("ok", ("Ask before any file is written.", "Refused for this user, always: net.fetch."))


SESSION_ENDED = "Your session ended. Sign in again."
SERVER_TOO_OLD_CREDIT = "This server is too old to show credit. Update the Mahiki server to a version that has GET /api/v1/credit."
DEVICE_NOT_PAIRED = ("This computer is not paired with the server. Type its device key, the one the owner made "
                     "with: mahiki device add.")
DEVICE_LIMIT_PREFIX = "Too many devices."  # the server's own text, naming the active devices, follows it
ENTRY_REFUSED = ("This server asks for its entry passphrase, and it was missing or wrong. Sign out if you are "
                 "signed in, then type the passphrase the owner set.")
ENTRY_LOCKED = "Too many wrong passphrases from this computer. Wait 15 minutes, then try again."
ENTRY_HEADER = "X-Entry-Passphrase"
WRONG_KEY_FOR_APPROVAL = "That key is not right. Nothing was approved."
UNKNOWN_REPLY = "The server sent something this app does not understand."
APPROVAL_CHANGED = "That action changed since you read it. Nothing was approved. Check the list again."
STOP_TIMEOUT_S = 10.0  # a stop must not hang the window for the two-minute request limit
MAX_ERROR_BYTES = 64 * 1024  # an error body is read this far at most; the message is shown cut short


def _seg(value: object) -> str:
    """An id from the server, escaped for a URL path segment: it cannot add a path, query or fragment."""
    return urllib.parse.quote(str(value), safe="")


def action_hash(action: str) -> str:
    """SHA-256 of the exact action text the user was shown. The server checks it before an approval runs."""
    return hashlib.sha256(action.encode("utf-8")).hexdigest()


RESERVED_SPEAKERS = frozenset({"you", "user", "me"})  # names that belong to the user's own messages


def speaker(name: str) -> str:
    """The label for a specialist's message. A specialist cannot take the user's label ("You")."""
    text = (name or "").strip()[:40]
    if not text:
        return "Mahiki"
    if text.lower() in RESERVED_SPEAKERS:
        return "Specialist"
    return text.capitalize()


def is_device_problem(message: str) -> bool:
    """True for the two device messages: this computer is not paired, or too many devices are in use."""
    return message in (DEVICE_NOT_PAIRED, ENTRY_REFUSED, ENTRY_LOCKED) or message.startswith(DEVICE_LIMIT_PREFIX)


def _pending_action(value: Any) -> str:
    """The exact action a task waits on. The server sends an object (tool, action, ...) or, from older
    servers, the text itself. The hash is taken over this text, so it must be the action, not a repr."""
    if isinstance(value, dict):
        action = value.get("action")
        return action if isinstance(action, str) else ""
    return value if isinstance(value, str) else ""


def _approve_body(key: str, shown_hash: str) -> dict[str, str]:
    if not shown_hash:  # the server would refuse it anyway; say so here, before anything is sent
        raise ApiError(APPROVAL_CHANGED)
    return {"decision": "approve", "key": key, "action_hash": shown_hash}


def _error_text(exc: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(exc.read(MAX_ERROR_BYTES) or b"{}").get("error", ""))[:200]
    except (json.JSONDecodeError, AttributeError, OSError, ValueError):
        return ""
SERVER_DOWN = "cannot reach the Mahiki server"
LOCKED = "Too many wrong tries for this name. Wait 15 minutes, then try again."


class HttpApi:
    """Talks to the Mahiki local server, API v1 (see docs/API.md on claude/backend-users).

    Every request is plain JSON with a timeout. The token from POST /login lives in memory only.
    A 401 means the token expired or was never valid: the UI then shows sign-in again.
    """

    API = "/api/v1"

    def __init__(self, base_url: str, user_name: str = "", timeout: float = 120.0, device_key: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.user_name = user_name
        self.timeout = timeout
        self._token = ""  # kept in memory only; never written to settings or logs
        self._device_key = device_key.strip()  # this computer's key, also memory only
        self._entry = ""  # the server's entry passphrase, if it has one

    def set_entry_passphrase(self, passphrase: str) -> None:
        """The server-wide passphrase, when the owner set one. Sent on every request; empty sends nothing."""
        self._entry = passphrase

    def set_device_key(self, device_key: str) -> None:
        """The device key for this computer. It is sent on every request; the window keeps it in the keyring or in memory."""
        self._device_key = device_key.strip()

    def _headers(self, auth: bool = True) -> dict[str, str]:
        headers = {"X-Requested-With": "mahiki"}  # required on every state-changing request
        headers["X-Device-Key"] = self._device_key  # every route needs a registered device
        if self._entry:
            headers[ENTRY_HEADER] = self._entry
        if auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def login(self, name: str, key: str) -> bool:
        """Sends the name and key once. False if the server refuses them. The key is never logged."""
        try:
            d = self._request("POST", "/login", {"name": name, "key": key}, auth=False)
        except ApiError as exc:
            if exc.status == 401 and str(exc) not in (DEVICE_NOT_PAIRED, ENTRY_REFUSED):
                return False  # a wrong name or key; a device problem is shown as it is
            raise  # 429 (locked or too many devices) and server errors reach the UI with their own message
        token = str(d.get("token", ""))
        if not token:
            return False
        self._token = token
        self.user_name = name
        return True

    def logout(self) -> None:
        """Ends the server-side token. Best effort: the local token is dropped either way."""
        try:
            self._request("POST", "/logout", {})
        except ApiError:
            pass
        finally:
            self._token = ""

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None,
                 auth: bool = True, timeout: float | None = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        address = check_url(self.base_url)
        if not address.ok:  # the token and the key never go to a plain http address on another host
            raise ApiError(address.message)
        if not self._device_key:  # the server refuses every route without a registered device key
            raise ApiError(DEVICE_NOT_PAIRED, status=401)
        headers = self._headers(auth)
        if data is not None:
            headers["Content-Type"] = "application/json"
        if auth and not self._token:
            raise ApiError(SESSION_ENDED, status=401)
        req = urllib.request.Request(self.base_url + self.API + path, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read(MAX_REPLY_BYTES + 1)
            if len(raw) > MAX_REPLY_BYTES:
                raise ApiError("the server sent more data than the app accepts")
            reply = json.loads(raw or b"{}")
            if not isinstance(reply, dict):  # every route answers with a JSON object
                raise ApiError(UNKNOWN_REPLY)
            return reply
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise ApiError("the server tried to redirect the request, so the app refused it", status=exc.code) from exc
            detail = _error_text(exc)
            if exc.code == 401:
                if detail == "entry passphrase needed":
                    raise ApiError(ENTRY_REFUSED, status=401) from exc
                if detail == "this device is not registered":
                    raise ApiError(DEVICE_NOT_PAIRED, status=401) from exc
                self._token = ""
                raise ApiError(SESSION_ENDED, status=401) from exc
            if exc.code == 404:
                raise ApiError("not found", status=404) from exc
            if exc.code == 429:
                if "wrong passphrases" in detail:
                    raise ApiError(ENTRY_LOCKED, status=429) from exc
                if "devices are already in use" in detail:  # the device limit names the active devices
                    raise ApiError(f"{DEVICE_LIMIT_PREFIX} {detail}", status=429) from exc
                raise ApiError(LOCKED, status=429) from exc
            if exc.code == 405:
                raise ApiError("This server does not allow that change.", status=405) from exc
            raise ApiError(detail or f"server answered {exc.code}", status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiError(SERVER_DOWN) from exc
        except json.JSONDecodeError as exc:
            raise ApiError("server sent something that is not JSON") from exc

    def status(self) -> ServerStatus:
        d = self._request("GET", "/status")
        models = tuple(ModelStatus(str(m.get("name", "")),
                                   None if m.get("installed") is None else bool(m.get("installed")),
                                   str(m.get("pull") or ""))
                       for m in d.get("models", []) if isinstance(m, dict))
        ollama = d.get("ollama", {}) or {}
        reachable = ollama.get("reachable")
        version = d.get("version")
        return ServerStatus(bool((d.get("server") or {}).get("up", True)),
                            None if reachable is None else bool(reachable), models,
                            version=version if isinstance(version, str) else None,
                            safe_mode=d.get("safe_mode") is True, heat=_heat_level(d.get("thermal")))

    # Background tasks and the kill switch, as documented in docs/API.md (PR #14).
    @staticmethod
    def _task_from(d: dict[str, Any]) -> Task:
        log = tuple(TaskLogLine(str(x.get("time", "")), str(x.get("event", "")), str(x.get("detail", "")))
                    for x in d.get("log", []) if isinstance(x, dict))
        # Only an explicit true is a dry run. A string "false", or a missing value, is shown as LIVE.
        grants = d.get("grants")
        grants = tuple(g for g in grants if isinstance(g, str)) if isinstance(grants, list) else ()
        return Task(str(d.get("id", "")), str(d.get("goal", "")), str(d.get("state", "")),
                    d.get("dry_run") is True, grants, _pending_action(d.get("pending_approval")), log)

    def list_tasks(self) -> list[Task]:
        return [self._task_from(t) for t in self._request("GET", "/tasks").get("tasks", []) if isinstance(t, dict)]

    def get_task(self, task_id: str) -> Task:
        return self._task_from(self._request("GET", f"/tasks/{_seg(task_id)}"))

    def create_task(self, goal: str, steps: list[dict[str, Any]], grants: list[str], dry_run: bool) -> Task:
        body = {"goal": goal, "steps": steps, "grants": grants, "dry_run": dry_run}
        return self._task_from(self._request("POST", "/tasks", body))

    def cancel_task(self, task_id: str) -> bool:
        try:
            return bool(self._request("POST", f"/tasks/{_seg(task_id)}/cancel", {}).get("ok", True))
        except ApiError as exc:
            if exc.status == 404:
                return False  # not active, or not this user's
            raise

    def decide_task(self, task_id: str, approve: bool, key: str = "", shown_hash: str = "") -> bool:
        body = _approve_body(key, shown_hash) if approve else {"decision": "deny"}
        try:
            return bool(self._request("POST", f"/tasks/{_seg(task_id)}/decide", body).get("ok", True))
        except ApiError as exc:
            if exc.status == 404:
                return False
            if exc.status == 403 and approve:
                raise ApiError(WRONG_KEY_FOR_APPROVAL, status=403) from exc
            raise

    def kill_switch(self) -> KillSwitch:
        d = self._request("GET", "/kill-switch")
        return KillSwitch(bool(d.get("engaged")), str(d.get("changed", "")), str(d.get("by", "")))

    def stop_my_tasks(self) -> int:
        """Stops only the signed-in user's active tasks. The global switch needs the admin key, so the app never sends it."""
        return int(self._request("POST", "/tasks/stop", {}, timeout=STOP_TIMEOUT_S).get("stopped", 0))

    def chat(self, message: str, conversation_id: str = "") -> Reply:
        body: dict[str, Any] = {"message": message}
        if conversation_id:
            body["conversation"] = conversation_id
        d = self._request("POST", "/chat", body)
        return Reply(
            task_id=str(d.get("task_id", "")),
            specialist=str(d.get("specialist", "")),
            state=str(d.get("state", "")),
            text=str(d.get("text", "")),
            checks=tuple(str(c) for c in d.get("checks", ())),
            plan=tuple(str(p) for p in d.get("plan", ())),
            conversation_id=str(d.get("conversation", "")),
        )

    def list_conversations(self) -> list[Conversation]:
        d = self._request("GET", "/conversations")
        return [Conversation(str(c["id"]), str(c.get("title") or "New chat"))
                for c in d.get("conversations", []) if isinstance(c, dict)]

    def new_conversation(self) -> str:
        try:
            return str(self._request("POST", "/conversations", {}).get("id", ""))
        except ApiError as exc:
            if exc.status == 409:
                raise ApiError("You have 100 chats. Delete one first.", status=409) from exc
            raise

    def open_conversation(self, conversation_id: str) -> list[ChatLine]:
        d = self._request("GET", f"/conversations/{_seg(conversation_id)}")
        roles = {"user": "You", "assistant": "Mahiki"}
        return [ChatLine(roles.get(str(t.get("role", "")), "Mahiki"), str(t.get("text", "")))
                for t in d.get("turns", []) if isinstance(t, dict)]

    def delete_conversation(self, conversation_id: str) -> bool:
        try:
            return bool(self._request("DELETE", f"/conversations/{_seg(conversation_id)}").get("ok"))
        except ApiError as exc:
            if exc.status == 404:
                return False
            raise

    def facts(self) -> list[Fact]:
        d = self._request("GET", "/memory")
        return [Fact(int(f["id"]), str(f["text"]), str(f.get("source", ""))) for f in d.get("facts", [])]

    def forget(self, fact_id: int) -> bool:
        try:
            return bool(self._request("DELETE", f"/memory/{int(fact_id)}").get("ok"))
        except ApiError as exc:
            if exc.status == 404:
                return False  # already gone, or not this user's
            raise

    def pending(self) -> list[Approval]:
        d = self._request("GET", "/approvals")
        return [Approval(int(a["id"]), str(a["task_id"]), str(a["tool"]), int(a["tier"]), str(a["action"]),
                         _count(a.get("expires_in")))
                for a in d.get("pending", [])]

    def decide(self, approval_id: int, approve: bool, key: str = "", shown_hash: str = "") -> bool:
        """Approving needs the user's key again, and the hash of the action text shown. The key is sent once and
        never kept. Deny needs neither."""
        body = _approve_body(key, shown_hash) if approve else {"decision": "deny"}
        try:
            return bool(self._request("POST", f"/approvals/{int(approval_id)}", body).get("ok"))
        except ApiError as exc:
            if exc.status == 404:
                return False  # no longer pending for this user
            if exc.status == 403 and approve:
                raise ApiError(WRONG_KEY_FOR_APPROVAL, status=403) from exc
            raise

    def get_rules(self) -> str:
        return str(self._request("GET", "/settings").get("rules", ""))

    def set_rules(self, rules: str) -> None:
        self._request("PUT", "/settings", {"rules": rules})

    def plan(self, task_id: str) -> list[PlanStep]:
        d = self._request("GET", f"/tasks/{_seg(task_id)}/plan")
        return [PlanStep(str(item.get("title", "")), str(item.get("state", "pending")))
                for item in d.get("plan", []) if isinstance(item, dict)]


    def notify_contacts(self) -> list[NotifyContact]:
        """Read only. There is no such route on the server yet, so this shows a clear message instead."""
        try:
            d = self._request("GET", "/notify/contacts")
        except ApiError as exc:
            if exc.status == 404:
                raise ApiError(NOTIFY_NO_ROUTE, status=404) from exc
            raise
        out = []
        for c in d.get("contacts", []):
            if not isinstance(c, dict):
                continue
            out.append(NotifyContact(str(c.get("name", "")), c.get("enabled") is True,
                                     str(c.get("channel", "sms")), str(c.get("phone_tail", ""))[-4:],
                                     str(c.get("language", "en")), str(c.get("quiet_start", "")),
                                     str(c.get("quiet_end", "")), c.get("calls") is True,
                                     c.get("calls_respect_quiet") is True))
        return out

    def credit(self) -> CreditView:
        try:
            return credit_from_json(self._request("GET", "/credit"))
        except ApiError as exc:
            if exc.status == 404:
                raise ApiError(SERVER_TOO_OLD_CREDIT, status=404) from exc
            raise

    def audit_summary(self) -> AuditSummary:
        try:
            return audit_from_json(self._request("GET", "/audit/summary"))
        except ApiError as exc:
            if exc.status == 404:
                raise ApiError(SERVER_TOO_OLD, status=404) from exc
            raise

    def policy(self) -> Policy:
        try:
            return policy_from_json(self._request("GET", "/policy"))
        except ApiError as exc:
            if exc.status == 404:
                raise ApiError(SERVER_TOO_OLD, status=404) from exc
            raise


MAX_REPLY_BYTES = 1_048_576  # no reply from the server needs more than 1 MiB


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could send the Bearer token to another host, so every redirect is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None  # urllib then raises HTTPError with the 3xx code


# No proxy: a proxy named in the environment would receive the key and the token in clear text
# (http to 127.0.0.1 is still plain http). The server is local or a named address the user checked.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


@dataclass
class Settings:
    server_url: str = "http://127.0.0.1:8765"
    ollama_url: str = "http://localhost:11434"
    chat_model: str = "qwen3.5:9b"
    code_model: str = "qwen2.5-coder:7b"
    small_model: str = "phi4-mini"
    user_name: str = ""
    speech_engine: str = "none"  # "none" (default, off) or "faster-whisper" (optional package)
    speech_model: str = "base"  # the faster-whisper model name, for example base, small, medium
    show_companion: bool = True  # the Mahiki companion on the Chat screen
    global_hotkey: bool = False  # the optional system-wide Stop hotkey; off by default
    language: str = "en"  # "en" or "hi"; applies after a restart
    text_size: str = "normal"  # normal, large or xlarge; applies at once
    extra: dict[str, Any] = field(default_factory=dict)
