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

DEFAULT_NO_ANSWER_S = 300.0  # five minutes; MAHIKI_APPROVAL_NO_ANSWER_S overrides it (the live tests use 2)


def no_answer_seconds() -> float:
    raw = os.environ.get("MAHIKI_APPROVAL_NO_ANSWER_S", "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_NO_ANSWER_S
    return value if value > 0 else DEFAULT_NO_ANSWER_S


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


def fingerprint(tool: str, args: dict[str, Any]) -> str:
    raw = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApprovalQueue:
    def __init__(self, tiers: dict[str, int] | None = None, clock=time.time, on_event: EventHook | None = None,
                 no_answer_s: float | None = None) -> None:
        self._lock = threading.Lock()
        self.no_answer_s = no_answer_seconds() if no_answer_s is None else no_answer_s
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

    def _add(self, task_id: str, tool: str, args: dict[str, Any], fp: str) -> Request:
        # Skip a duplicate pending request for the same action.
        scope = _SCOPE.get()
        for req in self._requests.values():
            if req.fingerprint == fp and req.status == "pending" and req.scope == scope:
                return req
        action = f"{tool} {json.dumps(args, sort_keys=True, default=str)}"
        req = Request(self._next, task_id, tool, self._tiers.get(tool, 3), action, fp, "pending", self.clock(), scope)
        self._requests[req.id] = req
        self._next += 1
        self._emit("approval_requested", approval_id=req.id, tool=tool, task_id=task_id)
        return req

    def seconds_left(self, req: Request) -> int:
        """Whole seconds until this pending request is denied for no answer. Never below 0."""
        return max(0, math.ceil(req.created + self.no_answer_s - self.clock()))

    def _expire(self) -> None:
        """Deny pending requests that have had no answer for too long. Call with the lock held."""
        now = self.clock()
        for req in self._requests.values():
            if req.status == "pending" and now - req.created >= self.no_answer_s:
                req.status = "denied"
                self._emit("approval_expired", approval_id=req.id, tool=req.tool, task_id=req.task_id)

    def pending(self) -> list[Request]:
        with self._lock:
            self._expire()
            return [r for r in self._requests.values() if r.status == "pending"]

    def decide(self, request_id: int, approve: bool) -> bool:
        with self._lock:
            self._expire()
            req = self._requests.get(request_id)
            if req is None or req.status != "pending":
                return False
            req.status = "approved" if approve else "denied"
            self._emit("approval_decided", approval_id=req.id, decision="approve" if approve else "deny", tool=req.tool)
            return True

    def revoke_all(self) -> None:
        """Drop every pending, approved and reserved request. Used when a user's key is reset."""
        with self._lock:
            for req in self._requests.values():
                if req.status in ("pending", "approved", "reserved"):
                    req.status = "denied"
