"""Helper: a well-formed study specialist reply, so a chat turn completes when a route answers."""
import json
import re


def study_reply(user: str) -> str:
    m = re.search(r"task_id: (\S+)", user)
    return json.dumps({"task_id": m.group(1) if m else "", "status": "ok", "artifacts": [],
                       "claims": [{"text": "A verb is a word that shows an action or a state.", "evidence_ref": None}],
                       "self_report": ""})
