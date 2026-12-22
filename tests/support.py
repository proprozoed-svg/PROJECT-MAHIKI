"""Shared helpers for tests. The scripted model plays the part of a cloud model."""
from __future__ import annotations

import json
import re
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.core import Core
from mahiki.gateway import ToolGateway
from mahiki.store import TaskStore

GOOD_CODE = "def add(a, b):\n    return a + b\n"
STUDY_CLAIM = "A verb is a word that shows an action or a state."


def task_id_from(user: str) -> str:
    return re.search(r"task_id: (\S+)", user).group(1)


def coder_json(user: str, content: str = GOOD_CODE, path: str = "solution.py", status: str = "ok", claims=None) -> str:
    return json.dumps(
        {
            "task_id": task_id_from(user),
            "status": status,
            "artifacts": [{"path": path, "content": content}],
            "claims": claims or [],
            "self_report": "",
        }
    )


def study_json(user: str) -> str:
    return json.dumps(
        {
            "task_id": task_id_from(user),
            "status": "ok",
            "artifacts": [],
            "claims": [{"text": STUDY_CLAIM, "evidence_ref": None}],
            "self_report": "",
        }
    )


def good_responder(system: str, user: str) -> str:
    if "the coder specialist" in system:
        return coder_json(user)
    return study_json(user)


def make_core(tmp: str | Path, responder=good_responder, store: TaskStore | None = None, approver=None, handlers=None):
    tmp = Path(tmp)
    gateway = ToolGateway(tmp / "sandbox", audit_path=tmp / "audit.jsonl", approver=approver, handlers=handlers)
    core = Core(store or TaskStore(":memory:"), gateway, ScriptedModel(responder))
    return core, gateway


def device_headers(svc, path: str = "", body=None, token: str | None = None) -> dict:
    """Headers with a registered device key, for tests that call the HTTP API.

    The device belongs to the user the request is for: the name in a login body, else the user of
    the bearer token, else the first user (for admin calls, which need no user). Each user gets one
    device, reused by later calls, so tests stay under the three-device limit. A server with no
    users gets a holder account first, because a device must belong to someone.
    """
    name = None
    if path.rstrip("/").endswith("/login") and isinstance(body, dict) and isinstance(body.get("name"), str):
        name = body["name"] if svc.find_user(body["name"]) is not None else None
    if name is None and token:
        user = svc.user_for_token(token)
        name = user.name if user is not None else None
    if name is None:
        users = svc.list_users()
        if not users:
            svc.create_user("Device Holder")
            users = svc.list_users()
        name = users[0]["name"]
    cache = svc.__dict__.setdefault("_test_device_keys", {})
    if name not in cache:
        cache[name] = svc.add_device(name, "Test device")["key"]
    return {"X-Device-Key": cache[name]}


def decide(svc, user, request_id, approve, **kw) -> bool:
    """Answer a chat request for a test about approval logic, not about the key. Only this one call treats
    the key as right; tests of the key itself call svc.decide() or the HTTP route."""
    with mock.patch.object(svc.users, "check_key", return_value=True):
        return svc.decide(user, request_id, approve, **kw)


def decide_task(svc, user, task_id, approve, **kw) -> bool:
    """The same as decide(), for a background task."""
    with mock.patch.object(svc.users, "check_key", return_value=True):
        return svc.decide_task(user, task_id, approve, **kw)


def approve_all(directory, approvals) -> None:
    """Test helper: approve every skill file in a folder by its exact hash, as the owner would."""
    from pathlib import Path
    from mahiki.skills import approve, digest_of

    for path in sorted(Path(directory).glob("*.md")):
        approve(directory, approvals, path.name, digest_of(path.read_bytes()))


def approve_pending(svc, user, request_id, approve=True):
    """Chat approval as the owner does it: the hash of the action they were shown. Nothing when not shown."""
    from mahiki.approvals import action_hash
    shown = next((i["action"] for i in svc.approvals(user) if i["id"] == request_id), None)
    return svc.decide(user, request_id, approve, action_hash(shown) if (approve and shown) else None)


def approve_task(svc, user, task_id, approve=True):
    """Task approval as the owner does it: the hash the task view shows for the waiting action."""
    view = svc.get_task(user, task_id) or {}
    shown = (view.get("pending_approval") or {}).get("action_hash") if approve else None
    return svc.decide_task(user, task_id, approve, shown)
