"""Tier-3 approvals. Asking is not allowing: a request is denied until you approve that exact action.

Each request is fingerprinted by tool plus arguments. An approval covers only that one fingerprint and is used once.
No answer means deny. The gateway calls approver() synchronously, so the first attempt is always denied,
and the request appears in the UI for you to approve. The next attempt with the same action can then run.
Every request, decision and use is reported to on_event, so the journal can record it.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

EventHook = Callable[[str, dict[str, Any]], None]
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


def fingerprint(tool: str, args: dict[str, Any], task_id: str = "") -> str:
    """One action. A background task passes its id, so an approval given to one task never covers
    the same action in another task. Chat approvals pass no id: a chat retry is a new task."""
    raw = json.dumps({"tool": tool, "args": args, "task": task_id}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApprovalQueue:
    def __init__(self, tiers: dict[str, int] | None = None, clock=time.time, on_event: EventHook | None = None) -> None:
        self._lock = threading.Lock()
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
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "approved":
                    req.status = "reserved"
                    return True
            self._add(task_id, tool, args, fp)
        return False

    def commit(self, task_id: str, tool: str, args: dict[str, Any]) -> None:
        """The reserved action ran. The approval is now used up."""
        fp = fingerprint(tool, args)
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "reserved":
                    req.status = "used"
                    self._emit("approval_used", approval_id=req.id, tool=tool, task_id=task_id)
                    return

    def release(self, task_id: str, tool: str, args: dict[str, Any]) -> None:
        """The reserved action failed. The approval goes back to approved, unspent."""
        fp = fingerprint(tool, args)
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "reserved":
                    req.status = "approved"
                    return

    def _add(self, task_id: str, tool: str, args: dict[str, Any], fp: str) -> Request | None:
        # Skip a duplicate pending request for the same action.
        for req in self._requests.values():
            if req.fingerprint == fp and req.status == "pending":
                return req
        if sum(1 for r in self._requests.values() if r.status == "pending") >= MAX_PENDING:
            return None  # too many waiting: refused without a new request, so memory stays bounded
        if len(self._requests) >= MAX_KEPT:
            for rid in [rid for rid, r in self._requests.items() if r.status not in _OPEN][: MAX_KEPT // 2]:
                del self._requests[rid]
        action = f"{tool} {json.dumps(args, sort_keys=True, default=str)}"
        req = Request(self._next, task_id, tool, self._tiers.get(tool, 3), action, fp, "pending", self.clock())
        self._requests[req.id] = req
        self._next += 1
        self._emit("approval_requested", approval_id=req.id, tool=tool, task_id=task_id)
        return req

    def pending(self) -> list[Request]:
        with self._lock:
            return [r for r in self._requests.values() if r.status == "pending"]

    def decide(self, request_id: int, approve: bool) -> bool:
        with self._lock:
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
