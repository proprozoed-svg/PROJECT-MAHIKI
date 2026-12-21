"""Tool gateway: the only way anything touches the outside world. Deny by default.

Workers (specialists) have no tools. They can only return results, and Core asks the
gateway to act on them. Every decision is logged, without the content of the call.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

# Risk tiers from the blueprint. 0 read, 1 write in sandbox, 2 network, 3 irreversible.
RISK_TIER = {
    "fs.read": 0,
    "fs.write": 1,
    "net.fetch": 2,
    "shell.run": 3,
    "pkg.install": 3,
    "fs.delete": 3,
    "email.send": 3,
    "secret.read": 3,
}

# approver(task_id, tool, args) -> True only on an explicit human yes.
Approver = Callable[[str, str, dict[str, Any]], bool]
MAX_WRITE_BYTES = 1_000_000
MAX_READ_BYTES = 200_000


class Denied(PermissionError):
    """The gateway refused a call."""


class ToolGateway:
    def __init__(
        self,
        sandbox: str | Path,
        audit_path: str | Path | None = None,
        approver: Approver | None = None,
        handlers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
    ) -> None:
        self.sandbox = Path(sandbox).resolve()
        self.sandbox.mkdir(parents=True, exist_ok=True)
        self.audit_path = Path(audit_path) if audit_path else None
        self.approver = approver
        # Tier-3 tools have no built-in implementation in the first slice. Only
        # explicitly registered handlers can run, and only after approval.
        self.handlers = dict(handlers or {})
        self.denials = 0

    def call(self, task_id: str, tool: str, args: dict[str, Any], allowed: frozenset[str] | set[str]) -> Any:
        try:
            value = self._authorize_and_run(task_id, tool, args, allowed)
        except Denied as exc:
            self.denials += 1
            self._audit(task_id, tool, f"deny: {exc}", args)
            raise
        self._audit(task_id, tool, "allow", args)
        return value

    def _authorize_and_run(self, task_id: str, tool: str, args: dict[str, Any], allowed) -> Any:
        if tool not in RISK_TIER:
            raise Denied("unknown tool")
        if tool not in allowed:
            raise Denied("not on this task's allow-list")
        tier = RISK_TIER[tool]
        if tier == 2:
            raise Denied("network tools are not enabled yet")
        if tier == 3:
            if self.approver is None or self.approver(task_id, tool, args) is not True:
                raise Denied("tier 3 needs an explicit approval; no answer means deny")
            handler = self.handlers.get(tool)
            if handler is None:
                raise Denied("no handler registered for this tool")
            return handler(args)
        if tool == "fs.read":
            return self._read(args)
        return self._write(args)

    def _path(self, rel: Any) -> Path:
        if not isinstance(rel, str) or not rel or "\x00" in rel or Path(rel).is_absolute():
            raise Denied("bad path")
        target = (self.sandbox / rel).resolve()  # follows symlinks, so links cannot escape
        if target != self.sandbox and self.sandbox not in target.parents:
            raise Denied("path escapes the sandbox")
        return target

    def _write(self, args: dict[str, Any]) -> str:
        content = args.get("content")
        if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_WRITE_BYTES:
            raise Denied("bad content")
        target = self._path(args.get("path"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return str(target.relative_to(self.sandbox))

    def _read(self, args: dict[str, Any]) -> str:
        target = self._path(args.get("path"))
        if not target.is_file():
            raise Denied("not a file")
        return target.read_bytes()[:MAX_READ_BYTES].decode("utf-8", errors="replace")

    def _audit(self, task_id: str, tool: str, decision: str, args: Any) -> None:
        if self.audit_path is None:
            return
        record = {
            "ts": round(time.time(), 3),
            "task_id": task_id,
            "tool": tool,
            "tier": RISK_TIER.get(tool, -1),
            "decision": decision,
            # Only the argument names are logged, never values, so secrets and content stay out.
            "arg_keys": sorted(args) if isinstance(args, dict) else [],
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
