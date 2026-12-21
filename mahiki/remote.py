"""Outbound model calls for one user (the cloud route). Each call passes, in order:
the daily token cap, the egress allow-list with the pinned address, and the secret scrub.
Each call writes one audit line to the user's audit.jsonl: host, sizes and decision, never content.

A cloud call needs a user's scope. Core sets it around every chat turn. Without one the call is
refused, so a model cannot reach the network on its own.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any, Iterator

from .egress import EgressDenied, EgressPolicy
from .limits import LimitExceeded, RateLimits


class RemoteDenied(PermissionError):
    """A cloud call was refused. The message is safe to show, and never holds a key or a prompt."""


_CURRENT: contextvars.ContextVar["RemoteGate | None"] = contextvars.ContextVar("mahiki_remote", default=None)


@contextlib.contextmanager
def scope(folder: str | Path | None, gate: "RemoteGate | None" = None) -> Iterator["RemoteGate | None"]:
    """Make this user's gate the current one for the enclosed work. None means no cloud calls at all."""
    if gate is None and folder is not None:
        gate = RemoteGate(folder)
    token = _CURRENT.set(gate)
    try:
        yield gate
    finally:
        _CURRENT.reset(token)


def current() -> "RemoteGate | None":
    return _CURRENT.get()


class RemoteGate:
    def __init__(self, folder: str | Path, policy: EgressPolicy | None = None,
                 limits: RateLimits | None = None, clock=time.time) -> None:
        self.folder = Path(folder)
        self.policy = policy or EgressPolicy(self.folder)
        self.limits = limits or RateLimits(self.folder, clock=clock)

    def call(self, url: str, body: bytes, headers: dict[str, str], estimate: int) -> dict[str, Any]:
        """POST one prepared body. Returns the parsed reply; raises RemoteDenied or EgressDenied."""
        try:
            reservation = self.limits.spend_admit(estimate)
        except LimitExceeded as exc:
            self._audit({"decision": "deny: daily token cap", "host": urllib.parse.urlsplit(url).hostname or "",
                         "bytes_out": 0, "bytes_in": 0, "scrubbed": 0})
            raise RemoteDenied(str(exc)) from None
        try:
            status, data = self.policy.request(url, "POST", body, headers, self._audit)
            if status != 200:
                raise RemoteDenied(f"the cloud service answered HTTP {status}")
            try:
                reply = json.loads(data)
            except ValueError:
                raise RemoteDenied("the cloud service sent a reply that is not JSON") from None
        except BaseException:
            self.limits.spend_settle(reservation, estimate)  # a failed call is charged its estimate
            raise
        usage = reply.get("usage") if isinstance(reply, dict) else None
        if isinstance(usage, dict):
            used = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "output_tokens"))
        else:
            used = estimate  # no usage in the reply: count the estimate, never less
        self.limits.spend_settle(reservation, used)
        return reply

    def _audit(self, record: dict[str, Any]) -> None:
        line = {"ts": round(time.time(), 3), "tool": "model.cloud", **record}
        with (self.folder / "audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")


__all__ = ["RemoteDenied", "RemoteGate", "current", "scope", "EgressDenied"]
