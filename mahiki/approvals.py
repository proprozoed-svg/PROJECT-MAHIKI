"""Tier-3 approvals. Asking is not allowing: a request is denied until you approve that exact action.

Each request is fingerprinted by tool plus arguments. An approval covers only that one fingerprint and is used once.
No answer means deny. The gateway calls approver() synchronously, so the first attempt is always denied,
and the request appears in the UI for you to approve. The next attempt with the same action can then run.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any


@dataclass
class Request:
    id: int
    task_id: str
    tool: str
    tier: int
    action: str  # exact text shown to you
    fingerprint: str
    status: str  # pending | approved | denied | used
    created: float


def fingerprint(tool: str, args: dict[str, Any]) -> str:
    raw = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApprovalQueue:
    def __init__(self, tiers: dict[str, int] | None = None, clock=time.time) -> None:
        self._lock = threading.Lock()
        self._requests: dict[int, Request] = {}
        self._next = 1
        self._tiers = tiers or {}
        self.clock = clock

    def approver(self, task_id: str, tool: str, args: dict[str, Any]) -> bool:
        """Matches the gateway Approver signature. Returns True only for a fingerprint you approved, once."""
        fp = fingerprint(tool, args)
        with self._lock:
            for req in self._requests.values():
                if req.fingerprint == fp and req.status == "approved":
                    req.status = "used"
                    return True
            self._add(task_id, tool, args, fp)
        return False

    def _add(self, task_id: str, tool: str, args: dict[str, Any], fp: str) -> Request:
        # Skip a duplicate pending request for the same action.
        for req in self._requests.values():
            if req.fingerprint == fp and req.status == "pending":
                return req
        action = f"{tool} {json.dumps(args, sort_keys=True, default=str)}"
        req = Request(self._next, task_id, tool, self._tiers.get(tool, 3), action, fp, "pending", self.clock())
        self._requests[req.id] = req
        self._next += 1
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
            return True
