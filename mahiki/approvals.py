"""Tier-3 approvals. Asking is not allowing: a request is denied until you approve that exact action.

Each request is fingerprinted by tool plus arguments. An approval covers only that one fingerprint and is used once.
No answer means deny. The gateway calls approver() synchronously, so the first attempt is always denied,
and the request appears in the UI for you to approve. The next attempt with the same action can then run.
A pending request with no answer after NO_ANSWER_S seconds is denied by the server (event approval_expired),
and it can no longer be approved, so nothing runs. Every request, decision and use is reported to on_event,
so the journal can record it.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import math
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

EventHook = Callable[[str, dict[str, Any]], None]
DEFAULT_NO_ANSWER_S = 300  # a waiting approval with no answer in this time is denied (five minutes)
MAX_PENDING = 50  # waiting requests per user; past this, new requests are refused (denied) at once
MAX_KEPT = 1000  # finished requests kept for the record; the oldest are dropped past this
_OPEN = ("pending", "approved", "reserved")


@dataclass
class Request:
    id: int
    task_id: str
    tool: str
    tier: int
    action: str  # exact text shown to you
    fingerprint: str
    status: str  # pending | approved | reserved | denied | used
    created: float
    decided: float = 0.0  # when the user said yes; an approval not used within the window expires
    scope: str | None = None  # the conversation that asked: an approval only ever matches within it


_SCOPE: contextvars.ContextVar[str | None] = contextvars.ContextVar("approval_scope", default=None)


@contextmanager
def approval_scope(scope: str) -> Iterator[None]:
    """Everything the gateway asks inside this block belongs to `scope` (a chat conversation, or a one-off).
    An approval asked under one scope is never used under another, so an old yes cannot run a new action."""
    token = _SCOPE.set(scope)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def no_answer_seconds(env=None) -> int:
    """The no-answer window: MAHIKI_APPROVAL_NO_ANSWER_S, or five minutes. Between 1 and 86400 seconds."""
    env = os.environ if env is None else env
    raw = env.get("MAHIKI_APPROVAL_NO_ANSWER_S")
    if not raw:
        return DEFAULT_NO_ANSWER_S
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("MAHIKI_APPROVAL_NO_ANSWER_S must be a whole number of seconds") from None
    if not 1 <= value <= 86400:
        raise ValueError("MAHIKI_APPROVAL_NO_ANSWER_S must be between 1 and 86400 seconds")
    return value


def action_hash(action: str) -> str:
    """SHA-256 of the exact action text the server shows (UTF-8). An approval sent with this hash
    is refused, and approves nothing, when the action has changed since it was shown."""
    return hashlib.sha256(action.encode("utf-8")).hexdigest()


class ActionChanged(Exception):
    """The action waiting for an answer is not the one the person was shown."""


class HashRequired(Exception):
    """A tier 2 or tier 3 approval must say which action it approves (its action_hash)."""


def fingerprint(tool: str, args: dict[str, Any], task_id: str = "") -> str:
    """One action. A background task passes its id, so an approval given to one task never covers
    the same action in another task. Chat approvals pass no id: a chat retry is a new task."""
    raw = json.dumps({"tool": tool, "args": args, "task": task_id}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApprovalQueue:
    def __init__(self, tiers: dict[str, int] | None = None, clock=time.time, on_event: EventHook | None = None,
                 ttl: int = DEFAULT_NO_ANSWER_S) -> None:
        self._lock = threading.Lock()
        self.ttl = ttl
        self._requests: dict[int, Request] = {}
        self._next = 1
        self._tiers = tiers or {}
        self.clock = clock
        self.on_event = on_event

    def _emit(self, event: str, **fields: Any) -> None:
        if self.on_event is not None:
            self.on_event(event, fields)

    def approver(self, task_id: str, tool: str, args: dict[str, Any]) -> bool:
        """Matches the gateway Approver signature. Returns True only for a fingerprint you approved.

        The approval is reserved, not spent. The gateway calls commit() after the action succeeds,
        or release() if it fails, so a failed action does not use up the approval.
        """
        fp = fingerprint(tool, args)
        scope = _SCOPE.get()
        with self._lock:
            self._expire_old()  # an approval nobody used within the window is spent for good
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "approved" and scope is not None and req.scope == scope:
                    req.status = "reserved"
                    return True
            self._add(task_id, tool, args, fp)
        return False

    def commit(self, task_id: str, tool: str, args: dict[str, Any]) -> None:
        """The reserved action ran. The approval is now used up."""
        fp = fingerprint(tool, args)
        scope = _SCOPE.get()
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "reserved" and req.scope == scope:
                    req.status = "used"
                    self._emit("approval_used", approval_id=req.id, tool=tool, task_id=task_id)
                    return

    def release(self, task_id: str, tool: str, args: dict[str, Any]) -> None:
        """The reserved action failed. The approval goes back to approved, unspent."""
        fp = fingerprint(tool, args)
        scope = _SCOPE.get()
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "reserved" and req.scope == scope:
                    req.status = "approved"
                    return

    def _add(self, task_id: str, tool: str, args: dict[str, Any], fp: str) -> Request | None:
        # Skip a duplicate pending request for the same action.
        scope = _SCOPE.get()
        for req in self._requests.values():
            if req.fingerprint == fp and req.status == "pending" and req.scope == scope:
                return req
        if sum(1 for r in self._requests.values() if r.status == "pending") >= MAX_PENDING:
            return None  # too many waiting: refused without a new request, so memory stays bounded
        if len(self._requests) >= MAX_KEPT:
            for rid in [rid for rid, r in self._requests.items() if r.status not in _OPEN][: MAX_KEPT // 2]:
                del self._requests[rid]
        action = f"{tool} {json.dumps(args, sort_keys=True, default=str)}"
        req = Request(self._next, task_id, tool, self._tiers.get(tool, 3), action, fp, "pending", self.clock(), scope=scope)
        self._requests[req.id] = req
        self._next += 1
        self._emit("approval_requested", approval_id=req.id, tool=tool, task_id=task_id)
        return req

    def _expire_old(self) -> None:
        """Deny every request with no answer in time. Called under the lock."""
        now = self.clock()
        for req in self._requests.values():
            if req.status == "pending" and now - req.created >= self.ttl:
                req.status = "denied"
                self._emit("approval_expired", approval_id=req.id, tool=req.tool, task_id=req.task_id)
            elif req.status == "approved" and now - req.decided >= self.ttl:
                req.status = "denied"  # said yes, but never used in time: it does not stay open
                self._emit("approval_expired", approval_id=req.id, tool=req.tool, task_id=req.task_id)

    def expires_in(self, req: Request) -> int:
        return max(0, math.ceil(req.created + self.ttl - self.clock()))

    def pending(self) -> list[Request]:
        with self._lock:
            self._expire_old()
            return [r for r in self._requests.values() if r.status == "pending"]

    def decide(self, request_id: int, approve: bool, expect_hash: str | None = None,
               require_hash: bool = False) -> bool:
        """Answer a waiting request. With expect_hash, an approval is refused (ActionChanged) unless the
        action still hashes to it, so nothing is approved that was not shown."""
        with self._lock:
            self._expire_old()
            req = self._requests.get(request_id)
            if req is None or req.status != "pending":
                return False
            if approve and require_hash and expect_hash is None and req.tier >= 2:
                raise HashRequired("this approval needs the action_hash of the action shown")
            if approve and expect_hash is not None and action_hash(req.action) != expect_hash:
                raise ActionChanged("the action changed since it was shown; nothing was approved")
            if not approve:
                req.status = "denied"  # a no counts at once, whatever the log does
            self._emit("approval_decided", approval_id=req.id, decision="approve" if approve else "deny", tool=req.tool)
            if approve:  # after its line: a yes that could not be written is not a yes
                req.status = "approved"
            req.decided = self.clock()
            return True

    def revoke_all(self) -> None:
        """Drop every pending, approved and reserved request. Used when a user's key is reset."""
        with self._lock:
            for req in self._requests.values():
                if req.status in ("pending", "approved", "reserved"):
                    req.status = "denied"
