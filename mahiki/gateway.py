"""Tool gateway: the only way anything touches the outside world. Deny by default.

Every tool call, built-in or registered later (for example an MCP tool), goes through
call(). Order of checks: allow-list, pre-action hooks, risk tier, approval, handler.
Hooks are hard guardrails: a hook that says no, or that crashes, stops the call.

Tiers are fixed. A tool's tier can be set once, when it is first registered, and never lowered
or changed afterwards. An approval is spent only when the action succeeds. A failed action gives
it back.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable
from types import MappingProxyType
from pathlib import Path
from typing import Any

from .egress import EgressDenied
from .limits import LimitExceeded

# Risk tiers from the blueprint. 0 read, 1 write in sandbox, 2 network, 3 irreversible.
RISK_TIER = {
    "fs.read": 0,
    "fs.write": 1,
    "net.fetch": 2,
    "notify.send": 2,  # family alerts: one message through the egress allow-list (notify_store.py)
    "web.browse": 1,  # a plain GET of a public https page, auto-approved; see egress.EgressPolicy.browse
    "model.cloud": 2,  # the cloud model route. The model cannot call it as a tool; the name exists so
                       # the owner's policy can deny it. See mahiki/remote.py.
    "screen.list_windows": 0,  # desktop: read-only, handlers are passed in per gateway (see desktop.py)
    "screen.focused_window": 0,  # read-only: foreground app, title, pid
    "screen.read_tree": 0,  # read-only: accessibility tree of one window; its text is untrusted data
    "app.open": 2,
    "shell.run": 3,
    "pkg.install": 3,
    "fs.delete": 3,
    "email.send": 3,
    "secret.read": 3,
    "payment.intent": 3,  # prepaid credit payment. Needs the phone tap unless under the owner's auto-approve limit.
}

# approver(task_id, tool, args) -> True only on an explicit human yes.
Approver = Callable[[str, str, dict[str, Any]], bool]
# hook(task_id, tool, args) -> None to allow, or a string reason to deny.
Hook = Callable[[str, str, dict[str, Any]], "str | None"]
# commit / release(task_id, tool, args): spend an approval after success, or give it back after failure.
Settle = Callable[[str, str, dict[str, Any]], None]
MAX_WRITE_BYTES = 1_000_000
SANDBOX_QUOTA_BYTES = 50_000_000  # all files in one user's sandbox together; an overwrite counts once
MAX_SANDBOX_FILES = 10_000  # empty files count too: the byte quota alone let a flood of 0-byte files in
USAGE_RESCAN_S = 60  # the running totals are re-counted from disk at most this often (catches outside changes)
_USAGE: dict[str, tuple[float, int, int]] = {}  # sandbox path -> (counted at, bytes, files)
_USAGE_LOCK = threading.Lock()
MAX_READ_BYTES = 200_000


# Destructive-command guard. It lives in the gateway, not in hooks or skill files, so it runs on every
# call, cannot be switched off by a hook or policy, and an approval cannot override it. A hook that
# allows everything does not weaken it. Words are matched after the shell's quoting is removed.
_SHELLISH_TOOLS = frozenset({"shell.run", "pkg.install"})
_DESTRUCTIVE = (
    (re.compile(r"\brm\b"), "rm"),
    (re.compile(r"\b(rmdir|rd|del|erase|unlink|shred|wipefs|mkfs\w*|format)\b"), "a deletion or format command"),
    (re.compile(r"\bdd\b.*\bof="), "dd writing to a device or file"),
    (re.compile(r"\bfind\b.*(-delete|-exec\s+rm)"), "find deleting files"),
    (re.compile(r"\bgit\s+clean\b"), "git clean"),
    (re.compile(r"\bgit\s+(reset\s+--hard|checkout\s+--\s*\.)"), "git discarding changes"),
    (re.compile(r"\b(rmtree|rmsync|remove|removedirs|rmdirs|unlinksync|rm_rf|deletefile)\b"), "a file-removal call"),
    (re.compile(r"\b(python[0-9.]*|perl|node|ruby|php|bash|sh|zsh|pwsh|powershell|cmd|eval)\b"),
     "an interpreter or eval (its code cannot be checked here)"),
    (re.compile(r"\$\(|`"), "command substitution (cannot be checked here)"),
)


def destructive_reason(tool: str, args: dict[str, Any]) -> str | None:
    """Why a shell-like call must be refused outright, or None. Checked for every call, first."""
    if tool not in _SHELLISH_TOOLS:
        return None
    text = " ".join(str(v) for v in args.values() if isinstance(v, str))
    text = re.sub(r"[\"'\\]", "", text).lower()  # quotes and backslashes do not hide a word
    text = re.sub(r"\s+", " ", text)
    for rx, what in _DESTRUCTIVE:
        if rx.search(text):
            return f"refused by the gateway: {what}; this is not allowed, whatever the approval"
    return None


class Denied(PermissionError):
    """The gateway refused a call."""


class NeedsApproval(Denied):
    """A tier-3 call with no approval yet. The request is now pending for the user."""


class ToolGateway:
    def __init__(
        self,
        sandbox: str | Path,
        audit_path: str | Path | None = None,
        approver: Approver | None = None,
        handlers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
        hooks: list[Hook] | None = None,
        on_commit: Settle | None = None,
        on_release: Settle | None = None,
        egress: Any = None,
        limits: Any = None,
        policy: Any = None,
        auto_approve: Callable[[str, Any], bool] | None = None,
    ) -> None:
        self.sandbox = Path(sandbox).resolve()
        self.policy = policy  # PolicyEngine: the owner's deny and ask rules, checked before tiers and approval
        # Optional: may a tier-3 call skip the phone tap? Only the credit tool sets it, and only for small
        # payments under the owner's limit. Deny rules, ask rules and require_approval still apply.
        self.auto_approve = auto_approve
        self.egress = egress  # EgressPolicy: net.fetch runs only through it, and only to the owner's hosts
        self.limits = limits  # RateLimits: per-tool, per-minute and daily caps
        self.sandbox.mkdir(parents=True, exist_ok=True)
        self.audit_path = Path(audit_path) if audit_path else None
        self.approver = approver
        self.on_commit = on_commit
        self.on_release = on_release
        self.hooks: list[Hook] = list(hooks or [])
        # Optional: True means stop now. Checked just before a file is replaced or deleted, so a stop
        # that lands during a step still leaves the file as it was. Only the background worker sets it.
        self.stop_check: Callable[[], bool] | None = None
        # Optional lock shared by everything that writes one user's sandbox (chat and background).
        self.file_lock: threading.Lock | None = None
        # Tools that need an approval of the exact action even though their tier is not 3. Set per run,
        # for example app.open when desktop dry run is off.
        self.require_approval: frozenset[str] = frozenset()
        self._tiers: dict[str, int] = dict(RISK_TIER)
        self.tiers = MappingProxyType(self._tiers)  # read-only view: tiers change only through register_tool
        # Tier-3 tools have no built-in implementation. Only registered handlers can run, and only after approval.
        self._handlers = dict(handlers or {})
        self.denials = 0

    def add_hook(self, hook: Hook) -> None:
        self.hooks.append(hook)

    def register_tool(self, name: str, tier: int, handler: Callable[[dict[str, Any]], Any]) -> None:
        """Add an external tool (for example from an MCP server). It gets no bypass: it runs through call().

        A name that already has a tier (built-in or registered) cannot be registered again, so a
        tool's tier can never be lowered after the fact.
        """
        if tier not in (0, 1, 2, 3):
            raise ValueError("tier must be 0-3")
        if name in self._tiers:
            raise ValueError(f"{name} already has a tier; tiers cannot be changed")
        self._tiers[name] = tier
        self._handlers[name] = handler

    def call(self, task_id: str, tool: str, args: dict[str, Any], allowed: frozenset[str] | set[str]) -> Any:
        try:
            value = self._authorize_and_run(task_id, tool, args, allowed)
        except Denied as exc:
            self.denials += 1
            self._audit(task_id, tool, f"deny: {exc}", args)
            raise
        self._audit_done(task_id, tool, args)
        return value

    def _audit_done(self, task_id: str, tool: str, args: Any, extra: dict[str, Any] | None = None) -> None:
        """The line after an action. When an attempt line is already on disk and this one cannot be written, the action
        has still happened: failing the call now would invite a second try. The next action is refused."""
        from .chainlog import ChainBroken
        try:
            self._audit(task_id, tool, "allow", args, extra)
        except (ChainBroken, OSError) as exc:
            if self._tiers.get(tool, 3) == 0:
                raise  # reads have no attempt line, so without this one nothing is handed out
            print(f"audit: {tool} ran, but its closing line could not be written ({type(exc).__name__})", file=sys.stderr)

    def _run_hooks(self, task_id: str, tool: str, args: dict[str, Any]) -> None:
        for hook in self.hooks:
            try:
                reason = hook(task_id, tool, args)
            except Exception:  # a broken hook fails closed
                raise Denied("hook error (fail closed)") from None
            if reason:
                raise Denied(f"hook: {reason}")

    def _authorize_and_run(self, task_id: str, tool: str, args: dict[str, Any], allowed) -> Any:
        if tool not in self._tiers:
            raise Denied("unknown tool")
        if tool not in allowed:
            raise Denied("not on this task's allow-list")
        reason = destructive_reason(tool, args)  # built in: before hooks, policy and approval
        if reason is not None:
            raise Denied(reason)
        self._run_hooks(task_id, tool, args)
        tier = self._tiers[tool]
        verdict, reason = self.policy.decide(tool, tier, task_id) if self.policy is not None else ("allow", "")
        if verdict == "deny":
            raise Denied(reason)
        net_fetch = tool == "net.fetch" and self.egress is not None
        browse = tool == "web.browse" and self.egress is not None
        if tier == 2 and tool not in self._handlers and not net_fetch:
            raise Denied("network tools are not enabled yet")
        if self.limits is not None:
            try:
                self.limits.admit(tool, tier, stage="request")
            except LimitExceeded as exc:
                raise Denied(str(exc)) from None
        if tool == "fs.delete":
            self._path(args.get("path"))  # bad or escaping paths are refused before anyone is asked
        approved = False
        needs_ask = verdict == "ask" or tool in self.require_approval
        skip_tap = (tier == 3 and not needs_ask and self.auto_approve is not None
                    and self.auto_approve(tool, args) is True)
        if (tier == 3 and not skip_tap) or needs_ask:
            if self.approver is None or self.approver(task_id, tool, args) is not True:
                if tier == 3:
                    raise NeedsApproval("tier 3 needs an explicit approval; no answer means deny")
                raise NeedsApproval("the owner's policy needs an explicit approval; no answer means deny")
            if self.policy is not None:
                again, why = self.policy.decide(tool, tier, task_id)  # the policy may have changed while we waited
                if again == "deny":
                    raise Denied(why)
            approved = True
        try:
            # Before the daily count, so calls that a damaged log stops do not use up the day's allowance.
            if net_fetch or browse:
                self._check_log()  # those two write their own attempt line, with the host
            elif tier > 0:
                self._audit(task_id, tool, "attempt", args)  # on disk before anything changes, or nothing runs
            if self.limits is not None:
                try:
                    self.limits.admit(tool, tier, stage="execute")  # the daily total counts what really runs
                except LimitExceeded as exc:
                    raise Denied(str(exc)) from None
            if net_fetch:
                value = self._egress_fetch(task_id, args)
            elif browse:
                value = self._egress_browse(task_id, args)
            else:
                value = self._run(tool, args)
        except BaseException:
            if approved and self.on_release is not None:
                self.on_release(task_id, tool, args)  # the failed action does not spend the approval
            raise
        if approved and self.on_commit is not None:
            try:
                self.on_commit(task_id, tool, args)
            except Exception as exc:  # the action ran: an error now would read as "it failed" and invite a second try
                print(f"approvals: {tool} ran, but its use could not be written ({type(exc).__name__})", file=sys.stderr)
        return value

    def _egress_browse(self, task_id: str, args: dict[str, Any]) -> Any:
        def record(extra: dict[str, Any]) -> None:
            decision = extra.pop("decision")
            if decision == "allow":
                self._audit_done(task_id, "web.browse", {}, extra)
            else:
                self._audit(task_id, "web.browse", decision, {}, extra=extra)

        try:
            return self.egress.browse(args, record)
        except EgressDenied as exc:
            raise Denied(f"egress: {exc}") from None

    def _egress_fetch(self, task_id: str, args: dict[str, Any]) -> Any:
        def record(extra: dict[str, Any]) -> None:
            decision = extra.pop("decision")
            if decision == "allow":
                self._audit_done(task_id, "net.fetch", {}, extra)
            else:
                self._audit(task_id, "net.fetch", decision, {}, extra=extra)

        try:
            return self.egress.fetch(args, record)
        except EgressDenied as exc:
            raise Denied(f"egress: {exc}") from None

    def _run(self, tool: str, args: dict[str, Any]) -> Any:
        if tool == "fs.read":
            return self._read(args)
        if tool == "fs.write":
            return self._write(args)
        if tool == "fs.delete":
            return self._delete(args)
        handler = self._handlers.get(tool)
        if handler is None:
            raise Denied("no handler registered for this tool")
        return handler(args)

    def _path(self, rel: Any) -> Path:
        if not isinstance(rel, str) or not rel or "\x00" in rel or Path(rel).is_absolute():
            raise Denied("bad path")
        target = (self.sandbox / rel).resolve()  # follows symlinks, so links cannot escape
        if target != self.sandbox and self.sandbox not in target.parents:
            raise Denied("path escapes the sandbox")
        return target

    def _guard(self):
        return self.file_lock if self.file_lock is not None else contextlib.nullcontext()

    def _stopped(self) -> bool:
        return self.stop_check is not None and bool(self.stop_check())

    def _write(self, args: dict[str, Any]) -> str:
        content = args.get("content")
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_WRITE_BYTES:
            raise Denied("bad content")
        target = self._path(args.get("path"))
        # Write a temporary file, then replace: the target is never half-written, and a stop is honoured
        # before the replace, so it leaves the old file in place. The folder is made under the same lock,
        # and only if the task is still running, so a deleted account's folder is not brought back.
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        with self._guard():
            if self._stopped():
                raise Denied("stopped before the file was written")
            size = len(content.encode("utf-8"))
            used, count = self._usage()
            existed = target.is_file()
            old = target.stat().st_size if existed else 0
            if used - old + size > SANDBOX_QUOTA_BYTES:
                raise Denied("the sandbox is full (quota reached); delete some files first")
            if not existed and count + 1 > MAX_SANDBOX_FILES:
                raise Denied(f"the sandbox holds {MAX_SANDBOX_FILES} files; delete some first")
            target.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(content, encoding="utf-8")
            if self._stopped():
                temp.unlink(missing_ok=True)
                raise Denied("stopped before the file was replaced")
            os.replace(temp, target)
            self._adjust(size - old, 0 if existed else 1)
        return str(target.relative_to(self.sandbox))

    def _usage(self) -> tuple[int, int]:
        """(bytes, files) in the sandbox. Kept as a running total, so a write does not walk the tree.
        Re-counted from disk at most once a minute."""
        key = str(self.sandbox)
        with _USAGE_LOCK:
            entry = _USAGE.get(key)
            if entry is not None and time.monotonic() - entry[0] < USAGE_RESCAN_S:
                return entry[1], entry[2]
        total, count = self._count()
        with _USAGE_LOCK:
            _USAGE[key] = (time.monotonic(), total, count)
        return total, count

    def _adjust(self, bytes_delta: int, files_delta: int) -> None:
        key = str(self.sandbox)
        with _USAGE_LOCK:
            entry = _USAGE.get(key)
            if entry is not None:
                _USAGE[key] = (entry[0], max(0, entry[1] + bytes_delta), max(0, entry[2] + files_delta))

    def _count(self) -> tuple[int, int]:
        total = count = 0
        if not self.sandbox.is_dir():
            return 0, 0
        for path in self.sandbox.rglob("*"):
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
                count += 1
        return total, count

    def _delete(self, args: dict[str, Any]) -> str:
        target = self._path(args.get("path"))
        if not target.is_file():
            raise Denied("not a file")
        with self._guard():
            if self._stopped():
                raise Denied("stopped before the file was deleted")
            size = target.stat().st_size
            target.unlink()
            self._adjust(-size, -1)
        return str(target.relative_to(self.sandbox))

    def _read(self, args: dict[str, Any]) -> str:
        target = self._path(args.get("path"))
        if not target.is_file():
            raise Denied("not a file")
        with target.open("rb") as fh:  # at most the cap is read, whatever the file size
            return fh.read(MAX_READ_BYTES).decode("utf-8", errors="replace")

    def _check_log(self) -> None:
        if self.audit_path is not None:
            from .chainlog import ChainLog
            ChainLog(self.audit_path).check()

    def _audit(self, task_id: str, tool: str, decision: str, args: Any, extra: dict[str, Any] | None = None) -> None:
        if self.audit_path is None:
            return
        record = {
            "ts": round(time.time(), 3),
            "task_id": task_id,
            "tool": tool,
            "tier": self._tiers.get(tool, -1),
            "decision": decision,
            # Only argument names are logged, never values, so secrets and content stay out.
            "arg_keys": sorted(args) if isinstance(args, dict) else [],
            **(extra or {}),  # egress only: host, byte counts and scrub count. Never content.
        }
        from .chainlog import ChainLog
        ChainLog(self.audit_path).append(record)  # hash-chained: an edited or deleted line is detected
