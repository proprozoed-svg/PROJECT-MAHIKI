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
from pathlib import Path
from typing import Any, Iterator

import os
from typing import Callable

from .egress import EgressDenied, EgressPolicy, _hostname, _label
from .limits import LimitExceeded, RateLimits


class RemoteDenied(PermissionError):
    """A cloud call was refused. The message is safe to show, and never holds a key or a prompt."""


_CURRENT: contextvars.ContextVar["RemoteGate | None"] = contextvars.ContextVar("mahiki_remote", default=None)


@contextlib.contextmanager
def scope(folder: str | Path | None, gate: "RemoteGate | None" = None) -> Iterator["RemoteGate | None"]:
    """Make this user's gate the current one for the enclosed work. None means no cloud calls at all."""
    if gate is None and folder is not None:
        gate = RemoteGate(folder, cloud=False)  # no policy and no safe mode in view, so no cloud calls
    token = _CURRENT.set(gate)
    try:
        yield gate
    finally:
        _CURRENT.reset(token)


def current() -> "RemoteGate | None":
    return _CURRENT.get()


CLOUD_FILE = "cloud.json"  # the owner's switch for this user's cloud route. Off unless the owner turns it on.
TOOL = "model.cloud"  # the policy name for the route: deny_tools can refuse it for one user
TIER = 2  # a remote call, like net.fetch


def cloud_enabled(folder: str | Path) -> bool:
    """Owner opt-in. A missing or unreadable file means off (fail closed)."""
    path = Path(folder) / CLOUD_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("enabled") is True


def set_cloud(folder: str | Path, enabled: bool) -> None:
    """Owner command line only. Atomic write."""
    path = Path(folder) / CLOUD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"enabled": bool(enabled)}), encoding="utf-8")
    os.replace(tmp, path)


class RemoteGate:
    """Every cloud call passes, in order: the owner's switch, server safe mode, the owner's policy for
    model.cloud, the per-minute and daily remote caps, the token cap, then the allow-list with pinning.
    Redirects are never followed on this route, so the key and the prompt go only to the listed host."""

    def __init__(self, folder: str | Path, policy: EgressPolicy | None = None,
                 limits: RateLimits | None = None, clock=time.time, engine=None,
                 server_safe: Callable[[], bool] | None = None, cloud: bool | None = None) -> None:
        self.folder = Path(folder)
        self.policy = policy or EgressPolicy(self.folder)
        self.limits = limits or RateLimits(self.folder, clock=clock)
        self.engine = engine  # PolicyEngine for this user, or None in tests that do not set rules
        self.server_safe = server_safe
        self._cloud_fixed = cloud  # tests pass a fixed value; the server reads the owner's file on every call

    @property
    def cloud(self) -> bool:
        return cloud_enabled(self.folder) if self._cloud_fixed is None else self._cloud_fixed

    def _refuse(self, url: str, reason: str) -> None:
        self._audit({"decision": f"deny: {reason}", "host": _label(_hostname(url)), "bytes_out": 0,
                     "bytes_in": 0, "scrubbed": 0})
        raise RemoteDenied(reason)

    def call(self, url: str, body: bytes, headers: dict[str, str], estimate: int) -> dict[str, Any]:
        """POST one prepared body. Returns the parsed reply; raises RemoteDenied or EgressDenied."""
        if not self.cloud:
            self._refuse(url, "the cloud route is off for this user (owner setting)")
        if self.server_safe is not None and self.server_safe():
            self._refuse(url, "safe mode is on")
        if self.engine is not None:
            verdict, reason = self.engine.decide(TOOL, TIER, "")
            if verdict != "allow":  # an ask rule would need an approval this route does not have yet
                self._refuse(url, reason or "policy does not allow the cloud route")
        try:
            reservation = self.limits.spend_admit(estimate)  # token cap first: a refused call uses no remote count
        except LimitExceeded as exc:
            self._refuse(url, str(exc))
        try:
            self.limits.admit(TOOL, TIER)  # per-minute and the daily remote cap, shared with net.fetch
        except LimitExceeded as exc:
            self.limits.spend_settle(reservation, 0)  # give back the tokens this refused call reserved
            self._refuse(url, str(exc))
        try:
            status, data = self.policy.request(url, "POST", body, headers, self._audit, follow=False)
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
        from .chainlog import ChainBroken, ChainLog
        try:
            ChainLog(self.folder / "audit.jsonl").append(
                {"ts": round(time.time(), 3), "tool": "model.cloud", **record})
        except (ChainBroken, OSError):
            if record.get("decision") != "allow":  # an answer that came back has its attempt line already
                raise


__all__ = ["RemoteDenied", "RemoteGate", "current", "scope", "EgressDenied", "cloud_enabled", "set_cloud"]
