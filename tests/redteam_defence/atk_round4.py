"""Group R: attacks on the round 3 fixes (written against 4d7281ce)."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from common import ATTACKER, JOURNAL_KEY, box, probe
from mahiki import journal
from mahiki.defence import PROBE_LIMIT, Guard
from mahiki.journal import Journal, head_path, verify


def _filled(tmp, n=10):
    path = Path(tmp) / "auth.jsonl"
    j = Journal(path, JOURNAL_KEY)
    for i in range(n):
        j.append("server", "security_banned", address=f"203.0.113.{i}")
    return path


@probe("R01", "Medium", "The log's signing key sits next to the log, so whoever edits the log can sign it again")
def r01():
    with tempfile.TemporaryDirectory() as tmp:
        path = _filled(tmp)
        beside = [p for p in Path(tmp).iterdir() if "key" in p.name]
        if not beside:
            return
        prev, out = "0" * 64, []
        for line in path.read_text().splitlines():
            rec = {**json.loads(line), "address": "198.51.100.1", "prev": prev}
            line = json.dumps(rec, sort_keys=True)
            prev = hashlib.sha256(line.encode()).hexdigest()
            out.append(line)
        path.write_text("\n".join(out) + "\n")
        journal._write_head(path, len(out), prev, beside[0].read_bytes())
        assert not verify(path, JOURNAL_KEY)[0], f"rewrote every address and re-signed with {beside[0].name} from the same folder; verify() says intact"


@probe("R02", "Medium", "Removing the log together with its head and key, or only the head and key, passes verify()")
def r02():
    bad = []
    for remove_log in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            path = _filled(tmp)
            if remove_log:
                path.unlink()
            else:
                path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
            for p in list(Path(tmp).iterdir()):
                if p != path:
                    p.unlink()
            if verify(path, JOURNAL_KEY)[0]:
                bad.append("all files deleted" if remove_log else "7 of 10 lines cut, head and key deleted")
    assert not bad, "; ".join(bad) + ": verify() says intact"


@probe("R03", "High", "A crash or power cut at the wrong moment locks every user out for good")
def r03():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)
        with mock.patch.object(journal, "_write_head", side_effect=OSError("power cut")):  # line written, head not
            b.call("POST", "/login", {"name": "Ana", "key": key})
        got = [b.call("POST", "/login", {"name": "Ana", "key": key}) for _ in range(3)]
        assert all(s == 200 for s, _ in got), f"after one interrupted write, correct logins answer {[s for s, _ in got]}"


@probe("R04", "High", "A crash at the wrong moment stops every tool for that user (audit log)")
def r04():
    from mahiki import chainlog
    from mahiki.gateway import ToolGateway
    with tempfile.TemporaryDirectory() as tmp:
        gw = ToolGateway(Path(tmp) / "sandbox", audit_path=Path(tmp) / "audit.jsonl")
        write = lambda: gw.call("t", "fs.write", {"path": "a", "content": "x"}, {"fs.write"})  # noqa: E731
        write()
        with mock.patch.object(chainlog, "_write_head", side_effect=OSError("power cut")):
            try:
                write()
            except OSError:
                pass
        try:
            write()
        except Exception as exc:
            raise AssertionError(f"after one interrupted write every call fails: {type(exc).__name__}: {exc}") from None


@probe("R05", "Medium", "Many addresses together can still hold unlimited server threads")
def r05():
    with box() as b:
        base, socks = threading.active_count(), []
        try:
            for i in range(700):
                s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(f"127.0.2.{i % 50 + 1}", 0))
                s.sendall(b"GET / HTTP/1.1\r\n")
                socks.append(s)
            time.sleep(0.5)
            held = threading.active_count() - base
        finally:
            for s in socks:
                s.close()
        assert held <= 600, f"50 addresses with 14 connections each hold {held} threads; there is no total cap"


@probe("R06", "Medium", "IPv4 visitors written the IPv6 way (::ffff:1.2.3.4) all share one ban")
def r06():
    guard = Guard(clock=lambda: 1000.0)
    for _ in range(PROBE_LIMIT + 1):
        guard.refused("::ffff:203.0.113.7", 404)
    assert guard.banned_for("::ffff:203.0.113.7") > 0
    assert guard.banned_for("::ffff:198.51.100.1") == 0, "one attacker's ban also blocks every other IPv4 visitor"


@probe("R07", "Low", "An approval can land on a different step than the one shown (race)")
def r07():
    with box() as b:
        uid, key = b.user()
        user = b.svc.users.find_by_name("Ana")
        store = b.svc.background
        steps = [{"tool": "fs.delete", "args": {"path": p}} for p in ("old.tmp", "photos.zip")]
        from mahiki.background import validate_new_task
        task = store.create(uid, validate_new_task({"goal": "g", "grants": ["fs.delete"], "steps": steps, "dry_run": False}))
        store.mark_running(task, "w")
        store.request_approval(task, "fs.delete", {"path": "old.tmp"}, "fp1")
        shown = store.get(uid, task)["pending_approval"]["action_hash"]
        real = store.get

        def get_then_move_on(*a, **k):
            view = real(*a, **k)
            with store._lock:
                store.db.execute("UPDATE bg_tasks SET pending = ? WHERE id = ?", (json.dumps(
                    {"tool": "fs.delete", "action": 'fs.delete {"path": "photos.zip"}', "fp": "fp2"}), task))
                store.db.commit()
            return view
        with mock.patch.object(store, "get", get_then_move_on):
            try:
                ok = b.svc.decide_task(user, task, True, shown)
            except Exception:
                return
        assert not ok, "the hash was checked for old.tmp, and the approval went to photos.zip"


@probe("R08", "High", "Approvals: wrong key, wrong hash or missing hash is accepted, or the real owner cannot approve")
def r08():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        folder = b.root / "users" / uid / "sandbox"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "a.txt").write_text("x")
        chat = b.call("POST", "/conversations", {}, token=token)[1]["id"]  # an approval counts in its own chat only
        ask = {"message": "delete a.txt", "conversation": chat}
        b.call("POST", "/chat", ask, token=token)
        item = b.call("GET", "/approvals", token=token)[1]["pending"][0]
        good = hashlib.sha256(item["action"].encode()).hexdigest()
        path = f"/approvals/{item['id']}"
        for body in ({}, {"key": "no", "action_hash": good}, {"key": key}, {"key": key, "action_hash": "0" * 64}):
            status, _ = b.call("POST", path, {"decision": "approve", **body}, token=token)
            assert status in (400, 403, 409), f"{sorted(body)} gave {status}"
        b.call("POST", "/chat", ask, token=token)
        assert (folder / "a.txt").exists()
        assert b.call("POST", path, {"decision": "approve", "key": key, "action_hash": good}, token=token)[0] == 200
        b.call("POST", "/chat", ask, token=token)
        assert not (folder / "a.txt").exists(), "a correct approval did not run"


@probe("R09", "High", "A stolen session can guess the approval key without limit")
def r09():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        b.call("POST", "/chat", {"message": "delete a.txt"}, token=token)
        item = b.call("GET", "/approvals", token=token)[1]["pending"][0]
        good = hashlib.sha256(item["action"].encode()).hexdigest()
        for i in range(8):
            b.call("POST", f"/approvals/{item['id']}", {"decision": "approve", "key": f"g{i}", "action_hash": good}, token=token)
        status, _ = b.call("POST", f"/approvals/{item['id']}", {"decision": "approve", "key": key, "action_hash": good}, token=token)
        assert status == 429, f"right key during the lock gave {status}"
        assert b.login("Ana", key), "login must still work"


@probe("R10", "Medium", "The request deadline cuts off a slow but honest model answer")
def r10():
    import mahiki.api as api
    from mahiki.adapters import ScriptedModel
    from tests.support import good_responder
    old, api.Handler.timeout = api.Handler.timeout, 0.5  # deadline is 3x this
    try:
        with box() as b:
            b.svc.workspaces.models = ScriptedModel(lambda s, u: time.sleep(2.5) or good_responder(s, u))
            _, key = b.user()
            token = b.login("Ana", key)
            assert b.call("POST", "/chat", {"message": "tell me a story"}, token=token)[0] == 200
    finally:
        api.Handler.timeout = old
