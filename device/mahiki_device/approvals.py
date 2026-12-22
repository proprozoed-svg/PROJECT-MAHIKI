"""Tier 2 approvals. A command runs only after a human approves that exact argv and cwd.

Approval is an HMAC over the approval id and the command's SHA-256, made with a key in
the device's state folder. The approve step runs on the device (``python -m mahiki_device
approve <id>``), so the key never travels over the bridge. Each approval is single-use.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path


def command_hash(argv: list[str], cwd: str) -> str:
    canon = json.dumps({"argv": argv, "cwd": cwd}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class ApprovalStore:
    def __init__(self, state_dir: str):
        self.root = Path(state_dir) / "approvals"
        self.pending_dir = self.root / "pending"
        self.done_dir = self.root / "done"
        self.key_path = Path(state_dir) / "approval.key"

    def ensure(self) -> None:
        for d in (self.pending_dir, self.done_dir):
            d.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(secrets.token_hex(32))

    def _key(self) -> bytes:
        return self.key_path.read_text().strip().encode("utf-8")

    def sign(self, approval_id: str, digest: str) -> str:
        return hmac.new(self._key(), f"{approval_id}:{digest}".encode(), hashlib.sha256).hexdigest()

    def request(self, argv: list[str], cwd: str, requester: str, reply_to: str | None) -> dict:
        self.ensure()
        approval_id = "ap_" + secrets.token_hex(6)
        record = {
            "id": approval_id, "argv": argv, "cwd": cwd, "requester": requester,
            "reply_to": reply_to, "digest": command_hash(argv, cwd), "created": time.time(),
        }
        (self.pending_dir / f"{approval_id}.json").write_text(json.dumps(record, indent=2))
        return record

    def list_pending(self) -> list[dict]:
        if not self.pending_dir.exists():
            return []
        return [json.loads(p.read_text()) for p in sorted(self.pending_dir.glob("*.json"))]

    def approve(self, approval_id: str) -> str:
        """Human step, run on the device. Returns the signature stored with the approval."""
        path = self.pending_dir / f"{_safe(approval_id)}.json"
        if not path.exists():
            raise KeyError(f"no pending approval {approval_id}")
        record = json.loads(path.read_text())
        sig = self.sign(record["id"], record["digest"])
        record["signature"] = sig
        record["approved_at"] = time.time()
        (self.done_dir / path.name).write_text(json.dumps(record, indent=2))
        path.unlink()
        return sig

    def deny(self, approval_id: str) -> None:
        path = self.pending_dir / f"{_safe(approval_id)}.json"
        if path.exists():
            path.unlink()

    def take_approved(self, approval_id: str, requester: str) -> dict | None:
        """Agent step. Returns the record only if its signature checks out and the same
        requester asks, then marks it used so it cannot run twice. Changing argv or cwd
        after approval breaks the signature."""
        try:
            path = self.done_dir / f"{_safe(approval_id)}.json"
        except ValueError:
            return None
        if not path.exists():
            return None
        record = json.loads(path.read_text())
        if record.get("requester") != requester:
            return None
        expected = self.sign(record["id"], command_hash(record["argv"], record["cwd"]))
        if not hmac.compare_digest(expected, record.get("signature", "")):
            return None
        path.rename(self.done_dir / (path.name + ".used"))
        return record


def _safe(approval_id: str) -> str:
    if not approval_id.startswith("ap_") or not all(c.isalnum() or c == "_" for c in approval_id):
        raise ValueError("bad approval id")
    return approval_id
