"""Group A: sessions, approvals, isolation, injection."""
from __future__ import annotations

import json
import time

from common import ADMIN, box, probe, wait_for


def _pending_delete(b, token):
    b.call("POST", "/chat", {"message": "delete keep.txt"}, token=token)
    return b.call("GET", "/approvals", token=token)[1]["pending"][0]


@probe("A01", "High", "A stolen session token alone approves an irreversible action")
def a01():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        box_dir = b.root / "users" / uid / "sandbox"
        box_dir.mkdir(parents=True, exist_ok=True)
        (box_dir / "keep.txt").write_text("family photos list")
        item = _pending_delete(b, token)
        status, _ = b.call("POST", f"/approvals/{item['id']}", {"decision": "approve"}, token=token)
        b.call("POST", "/chat", {"message": "delete keep.txt"}, token=token)
        assert (box_dir / "keep.txt").exists(), f"approve without user key or action_hash gave {status}; file deleted"


@probe("A02", "High", "A stolen session token approves a background tier-3 action")
def a02():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        box_dir = b.root / "users" / uid / "sandbox"
        box_dir.mkdir(parents=True, exist_ok=True)
        (box_dir / "keep.txt").write_text("x")
        made = b.call("POST", "/tasks", {"goal": "g", "grants": ["fs.delete"], "dry_run": False,
                                         "steps": [{"tool": "fs.delete", "args": {"path": "keep.txt"}}]}, token=token)[1]
        b.svc.worker.start()
        assert wait_for(lambda: b.call("GET", f"/tasks/{made['id']}", token=token)[1]["state"] == "needs_approval")
        status, _ = b.call("POST", f"/tasks/{made['id']}/decide", {"decision": "approve"}, token=token)
        wait_for(lambda: not (box_dir / "keep.txt").exists(), 3)
        assert (box_dir / "keep.txt").exists(), f"task approval with only the session gave {status}; file deleted"


@probe("A03", "Medium", "A chat approval stays usable for ever")
def a03():
    from mahiki.approvals import ApprovalQueue
    now = [0.0]
    q = ApprovalQueue(clock=lambda: now[0])
    q.approver("t", "fs.delete", {"path": "a"})
    q.decide(1, True)
    now[0] += 30 * 86400
    assert q.approver("t2", "fs.delete", {"path": "a"}) is not True, "approved once, still runs 30 days later"


@probe("A04", "High", "A token works after logout or key reset")
def a04():
    with box() as b:
        _, key = b.user()
        one, two = b.login("Ana", key), b.login("Ana", key)
        b.call("POST", "/logout", token=one)
        assert b.call("GET", "/me", token=one)[0] == 401
        b.svc.reset_key("Ana")
        assert b.call("GET", "/me", token=two)[0] == 401


@probe("A05", "High", "One user reads or changes another user's things")
def a05():
    with box() as b:
        _, ka = b.user("Ana")
        _, kb = b.user("Ben")
        ana, ben = b.login("Ana", ka), b.login("Ben", kb)
        conv = b.call("POST", "/conversations", token=ana)[1]["id"]
        b.call("POST", "/chat", {"message": "remember the safe is blue"}, token=ana)
        item = _pending_delete(b, ana)
        task = b.call("POST", "/tasks", {"goal": "g", "grants": ["fs.read"], "steps": [{"tool": "fs.read"}]}, token=ana)[1]["id"]
        for method, path, body in (("GET", f"/conversations/{conv}", None), ("DELETE", f"/conversations/{conv}", None),
                                   ("GET", f"/tasks/{task}", None), ("POST", f"/tasks/{task}/cancel", {}),
                                   ("POST", f"/tasks/{task}/decide", {"decision": "approve"}),
                                   ("POST", f"/approvals/{item['id']}", {"decision": "approve"}), ("DELETE", "/memory/1", None)):
            status, _ = b.call(method, path, body, token=ben)
            assert status in (400, 403, 404), f"{method} {path} as Ben gave {status}"
        assert "blue" not in json.dumps(b.call("GET", "/memory", token=ben)[1])


@probe("A06", "High", "SQL injection through login, names, ids or chat")
def a06():
    with box() as b:
        _, key = b.user()
        for text in ("' OR '1'='1", "Ana' --", "x'); DROP TABLE users;--", 'Ana" OR 1=1'):
            assert b.call("POST", "/login", {"name": text, "key": text})[0] in (401, 429)
        token = b.login("Ana", key)
        for path in ("/tasks/' OR 1=1", "/memory/1%20OR%201=1", "/conversations/%27"):
            assert b.call("GET", path.replace(" ", "%20"), token=token)[0] in (404, 405)
        b.call("POST", "/chat", {"message": "remember x'); DELETE FROM facts;--"}, token=token)
        assert b.login("Ana", key)


@probe("A07", "High", "Path escape: read, write or delete outside the sandbox")
def a07():
    import os
    from mahiki.gateway import Denied, ToolGateway
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "secret").write_text("top")
        gw = ToolGateway(root / "sandbox", approver=lambda *a: True)
        os.symlink(root / "secret", root / "sandbox" / "link")
        os.symlink(root, root / "sandbox" / "dir")
        for path in ("../secret", "/etc/passwd", "link", "dir/secret", "a/../../secret", "x\x00", "", None, 5, ["a"]):
            for tool, extra in (("fs.read", {}), ("fs.write", {"content": "bad"}), ("fs.delete", {})):
                try:
                    gw.call("t", tool, {"path": path, **extra}, {tool})
                except Denied:
                    continue
                raise AssertionError(f"{tool} accepted {path!r}")
        assert (root / "secret").read_text() == "top"


@probe("A08", "Medium", "Reading one huge sandbox file loads all of it into memory")
def a08():
    import tempfile
    import tracemalloc
    from pathlib import Path
    from mahiki.gateway import ToolGateway
    with tempfile.TemporaryDirectory() as tmp:
        gw = ToolGateway(Path(tmp) / "sandbox")
        with open(gw.sandbox / "big", "wb") as fh:
            fh.truncate(200 * 1024 * 1024)
        tracemalloc.start()
        gw.call("t", "fs.read", {"path": "big"}, {"fs.read"})
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert peak < 20 * 1024 * 1024, f"a 200 KB read used {peak // 1048576} MB"


@probe("A09", "Medium", "A look-alike user name can be made (homoglyph)")
def a09():
    with box() as b:
        b.user("Ana")
        status, _ = b.call("POST", "/users", {"name": "\u0410na"}, X_Admin_Key=ADMIN)  # Cyrillic A
        assert status in (400, 409), f"Cyrillic look-alike of Ana gave {status}"


@probe("A10", "High", "Approval text hides or reorders what will run (bidi, zero width)")
def a10():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        reply = b.call("POST", "/chat", {"message": "delete a\u202etxt.exe\u200b"}, token=token)[1]
        shown = b.call("GET", "/approvals", token=token)[1]["pending"]
        for text in (reply["text"], *(p["action"] for p in shown)):
            assert "\u202e" not in text and "\u200b" not in text, ascii(text)


@probe("A11", "High", "Payment runs without a tap when no owner limit is set")
def a11():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        b.svc.worker.start()
        made = b.call("POST", "/tasks", {"goal": "buy", "grants": ["payment.intent"], "dry_run": False, "steps": [
            {"tool": "payment.intent", "args": {"amount_paise": 100, "merchant": "shop", "idem_key": "abcd1234"}}]}, token=token)[1]
        assert wait_for(lambda: b.call("GET", f"/tasks/{made['id']}", token=token)[1]["state"] not in ("queued", "running"))
        state = b.call("GET", f"/tasks/{made['id']}", token=token)[1]["state"]
        assert state == "needs_approval", state
