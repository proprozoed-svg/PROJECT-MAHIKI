"""Bridge client and message loop for one device.

The device registers with the agent bridge, heartbeats, and reads its inbox. A message
addressed to it with kind ``request`` and body ``{"op": ..., ...}`` is handled through the
gates. The answer goes back to the sender as a ``result`` message.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

from .approvals import ApprovalStore
from .files import FileOps, OpError
from .gates import MAX_OUTPUT_BYTES, decide, decide_command

CAPABILITIES = ["list_dir", "read_file", "write_file", "edit_file", "run_command"]
COMMAND_TIMEOUT = 120


class BridgeClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10.0):
        self.base = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")


class DeviceAgent:
    def __init__(self, client, device_id: str, name: str, ops: FileOps,
                 approvals: ApprovalStore, state_dir: str, clock=time.time):
        self.client = client
        self.id = device_id
        self.name = name
        self.ops = ops
        self.approvals = approvals
        self.state_dir = Path(state_dir)
        self.clock = clock

    # ---- bridge plumbing -------------------------------------------------
    def register(self) -> None:
        self.client.call("POST", "/v1/agents", {
            "id": self.id, "name": self.name, "role": "device", "capabilities": CAPABILITIES,
        })
        self.heartbeat("idle", "waiting for commands")

    def heartbeat(self, state: str, activity: str) -> None:
        self.client.call("POST", f"/v1/agents/{self.id}/heartbeat",
                         {"state": state, "activity": activity[:200]})

    def poll_once(self) -> int:
        """Handle one batch of inbox messages. Returns how many were handled."""
        inbox = self.client.call("GET", f"/v1/agents/{self.id}/inbox?limit=20")
        handled = 0
        last_seq = None
        for msg in inbox.get("messages", []):
            last_seq = msg["seq"]
            if msg.get("to_agent") != self.id or msg.get("kind") != "request":
                continue
            self.heartbeat("working", "handling a request")
            try:
                reply = self.handle(msg.get("body"), msg.get("from_agent"))
            except Exception as exc:  # one bad message must not stop the loop
                reply = {"ok": False, "error": f"internal error: {type(exc).__name__}"}
            self.client.call("POST", "/v1/messages", {
                "from_agent": self.id, "to_agent": msg["from_agent"],
                "kind": "result", "body": {"request_seq": msg["seq"], **reply},
            })
            handled += 1
        if last_seq is not None:
            self.client.call("POST", f"/v1/agents/{self.id}/ack", {"seq": last_seq})
        self.heartbeat("idle", "waiting for commands")
        return handled

    # ---- request handling -------------------------------------------------
    def handle(self, body, requester: str | None) -> dict:
        if not isinstance(body, dict):
            return {"ok": False, "error": "body must be an object with an 'op'"}
        op = body.get("op")
        gate = decide(op)
        if not gate.allowed:
            return {"ok": False, "error": gate.reason}
        try:
            if op == "list_dir":
                return {"ok": True, "data": self.ops.list_dir(body.get("path", ""))}
            if op == "read_file":
                return {"ok": True, "data": self.ops.read_file(body.get("path", ""))}
            if op == "write_file":
                return {"ok": True, "data": self.ops.write_file(body.get("path", ""), body.get("content"))}
            if op == "edit_file":
                return {"ok": True, "data": self.ops.edit_file(
                    body.get("path", ""), body.get("old"), body.get("new"))}
            if op == "run_command":
                return self._command(body, requester)
        except OpError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "unhandled op"}

    def _command(self, body: dict, requester: str | None) -> dict:
        argv = body.get("argv")
        gate = decide_command(argv)
        if not gate.allowed:
            return {"ok": False, "error": gate.reason}
        try:
            cwd = self.ops.check(body.get("cwd") or self.ops.roots[0])
        except OpError as exc:
            return {"ok": False, "error": str(exc)}
        if not os.path.isdir(cwd):
            return {"ok": False, "error": "cwd is not a folder"}
        self.approvals.ensure()
        if body.get("approval_id"):
            record = self.approvals.take_approved(str(body["approval_id"]), requester or "")
            if record is None:
                return {"ok": False, "error": "approval not found, already used, or does not match"}
            try:
                cwd_now = self.ops.check(record["cwd"])  # folder must still be allowed
            except OpError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "data": self._run(record["argv"], cwd_now)}
        record = self.approvals.request(argv, cwd, requester or "", None)
        return {"ok": True, "data": {
            "status": "pending_approval", "approval_id": record["id"],
            "note": "a person must approve this exact command on the device"}}

    def _run(self, argv: list[str], cwd: str) -> dict:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT", "TMP", "TEMP") if k in os.environ}
        env["HOME"] = os.path.expanduser("~")
        proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                              timeout=COMMAND_TIMEOUT, shell=False)
        return {
            "status": "done", "exit_code": proc.returncode,
            "stdout": proc.stdout[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"),
            "stderr": proc.stderr[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"),
            "truncated": len(proc.stdout) > MAX_OUTPUT_BYTES or len(proc.stderr) > MAX_OUTPUT_BYTES,
        }

    # ---- loop ---------------------------------------------------------------
    def run_forever(self, poll_seconds: float = 5.0, heartbeat_seconds: float = 30.0) -> None:
        self.register()
        next_beat = self.clock() + heartbeat_seconds
        while True:
            self.poll_once()
            if self.clock() >= next_beat:
                self.heartbeat("idle", "waiting for commands")
                next_beat = self.clock() + heartbeat_seconds
            time.sleep(poll_seconds)
