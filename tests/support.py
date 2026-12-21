"""Shared helpers for tests. The scripted model plays the part of a cloud model."""
from __future__ import annotations

import json
import re
from pathlib import Path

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


def approve_all(directory, approvals) -> None:
    """Test helper: approve every skill file in a folder by its exact hash, as the owner would."""
    from pathlib import Path
    from mahiki.skills import approve, digest_of

    for path in sorted(Path(directory).glob("*.md")):
        approve(directory, approvals, path.name, digest_of(path.read_bytes()))
