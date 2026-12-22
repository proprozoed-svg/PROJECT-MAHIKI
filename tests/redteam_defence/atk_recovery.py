"""Group T: does the owner's recovery command really bring the server back? (written against 47a0c968)"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from common import ROOT, Box, probe


def _recover(root: Path) -> None:
    done = subprocess.run([sys.executable, "-m", "mahiki", "quarantine-auth-log"], cwd=ROOT, capture_output=True, text=True,
                          timeout=60, env={**os.environ, "MAHIKI_HOME": str(root)})
    assert done.returncode == 0, "the command failed: " + (done.stderr.strip().splitlines() or ["no message"])[-1]


@probe("T01", "High", "After a restore on a new computer, the owner's recovery command does not bring chat and tools back")
def t01():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "home"
        b = Box(root)
        _, key = b.user()
        token = b.login("Ana", key)
        assert b.call("POST", "/chat", {"message": "write a python function"}, token=token)[1]["state"] == "done"
        b.close()
        with mock.patch.dict(os.environ, {"MAHIKI_AUDIT_KEY": f"{tmp}/other/audit.key", "MAHIKI_BACKUP_KEY": f"{tmp}/other/backup.key", "MAHIKI_CREDIT_KEY": f"{tmp}/other/credit.key"}):
            _recover(root)
            b = Box(root)
            status, body = b.call("POST", "/login", {"name": "Ana", "key": key})
            chat = b.call("POST", "/chat", {"message": "write a python function"}, token=(body or {}).get("token"))
            b.close()
        assert status == 200, f"login after recovery gives {status}"
        assert chat[0] == 200 and chat[1]["state"] == "done", f"login works again, but chat gives {chat[0]} {str(chat[1])[:120]}"


@probe("T02", "High", "The recovery command does not work while the server is running")
def t02():
    with tempfile.TemporaryDirectory() as tmp:
        b = Box(Path(tmp) / "home")
        _, key = b.user()
        b.login("Ana", key)
        path = b.root / "auth.jsonl"
        path.write_text("\n".join(path.read_text().splitlines()[:1]) + "\n")
        assert b.call("POST", "/login", {"name": "Ana", "key": key})[0] != 200, "setup: not blocked"
        _recover(b.root)
        status = b.call("POST", "/login", {"name": "Ana", "key": key})[0]
        b.close()
        assert status == 200, f"login after recovery gives {status}"


@probe("T03", "High", "After the data folder is renamed, the owner's recovery command does not bring chat and tools back")
def t03():
    with tempfile.TemporaryDirectory() as tmp:
        b = Box(Path(tmp) / "home")
        _, key = b.user()
        token = b.login("Ana", key)
        assert b.call("POST", "/chat", {"message": "write a python function"}, token=token)[1]["state"] == "done"
        b.close()
        new = Path(tmp) / "new-place"
        (Path(tmp) / "home").rename(new)
        _recover(new)
        b = Box(new)
        status, body = b.call("POST", "/login", {"name": "Ana", "key": key})
        chat = b.call("POST", "/chat", {"message": "write a python function"}, token=(body or {}).get("token"))
        b.close()
        assert status == 200 and chat[0] == 200 and chat[1]["state"] == "done", f"login {status}, chat {chat[0]} {str(chat[1])[:80]}"
