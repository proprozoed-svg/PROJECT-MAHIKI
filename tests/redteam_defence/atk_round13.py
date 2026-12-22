"""Group N: attacks on the round 12 fixes (PR #34, written against af0914bf)."""
from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import atk_bridge
from atk_writeahead import ALL, PHONE, alerts, cut, fail_at, folder, lines, PowerCut, quiet
from common import ATTACKER, JOURNAL_KEY, PROBES, ROOT, Box, box, probe
from mahiki.background import validate_new_task
from mahiki.gateway import ToolGateway
from mahiki.journal import head_path, verify
from mahiki.recovery import quarantine_logs
from mahiki.notify import AndroidSmsGateway, FakeNotifier, Transient

PROBES.clear()  # the two files imported for their helpers run as groups of their own


def used_home(path, name="Ana"):
    b = Box(path)
    try:
        uid, key = b.user(name)
        token = b.login(name, key)
        for _ in range(2):
            b.call("POST", "/chat", {"message": "write a python function"}, token=token)
    finally:
        b.close()
    return uid


def notices(home):
    """Does the server refuse this folder, or recovery say that something is gone?"""
    try:
        b = Box(home)
    except Exception:
        return True
    try:
        return bool(b.svc.quarantine_logs()["details"])
    finally:
        b.close()


# --- records that follow a moved folder ----------------------------------------------------------

@probe("N01", "High", "A power cut while the records are moved loses them, so a deleted log is not noticed")
def n01():
    bad = []
    with folder() as tmp:
        from mahiki.backup import settle_home
        for n in range(1, 60):
            home, moved = tmp / f"h{n}", tmp / f"m{n}"
            for _ in range(3):
                from mahiki.journal import Journal
                Journal(home / "auth.jsonl", JOURNAL_KEY).append("server", "login_ok")
            settle_home(home)
            for p in (home / "auth.jsonl", head_path(home / "auth.jsonl")):
                p.unlink()
            os.rename(home, moved)
            reached, _ = fail_at(n, lambda: settle_home(moved), PowerCut())
            settle_home(moved)
            if verify(moved / "auth.jsonl", JOURNAL_KEY)[0] is not False:
                bad.append(n)
            if not reached:
                break
    assert not bad, f"cut at step {bad}"


@probe("N02", "Low", "Delete a log and home.id, and leave an empty folder at the old place: nothing is noticed")
def n02():
    with folder() as tmp:
        uid = used_home(tmp / "home")
        for p in (tmp / "home" / "auth.jsonl", tmp / "home" / "users" / uid / "journal.jsonl"):
            p.unlink()
            head_path(p).unlink()
        (tmp / "home" / "home.id").unlink()
        os.rename(tmp / "home", tmp / "moved")
        (tmp / "home").mkdir()  # the known limit names home.id and every account; this needs only home.id
        assert notices(tmp / "moved"), "two logs deleted and nothing said, though no account was changed"


@probe("N03", "Low", "Put another home's id in the moved folder: its deleted logs are not noticed")
def n03():
    with folder() as tmp:
        used_home(tmp / "other", "Ben")
        uid = used_home(tmp / "home")
        for p in (tmp / "home" / "auth.jsonl", tmp / "home" / "users" / uid / "journal.jsonl"):
            p.unlink()
            head_path(p).unlink()
        shutil.copy(tmp / "other" / "home.id", tmp / "home" / "home.id")
        os.rename(tmp / "home", tmp / "moved")
        shutil.rmtree(tmp / "home", ignore_errors=True)
        assert notices(tmp / "moved"), "two logs deleted and nothing said, though no account was changed"


@probe("N04", "Medium", "An honest copy, move, move back or second home locks the owner out")
def n04():
    with folder() as tmp:
        uid = used_home(tmp / "a")
        steps = []

        def opens(name, what):
            try:
                b = Box(tmp / name)
                try:
                    b.svc.create_user(what.replace(" ", ""))
                    b.svc.workspaces.for_user(uid).journal.append(uid, "chat")
                finally:
                    b.close()
            except Exception as exc:
                steps.append(f"{what}: {type(exc).__name__}: {exc}"[:160])
        opens("a", "first")
        os.rename(tmp / "a", tmp / "b"); opens("b", "moved")
        os.rename(tmp / "b", tmp / "a"); opens("a", "moved back")
        shutil.copytree(tmp / "a", tmp / "c"); opens("c", "a copy")
        opens("a", "the original after the copy")
        opens("c", "the copy again")
        shutil.rmtree(tmp / "a"); opens("c", "the copy when the original is gone")
        with contextlib.suppress(Exception):
            Box(tmp / "a").close()
        quarantine_logs(tmp / "a", JOURNAL_KEY, "test")  # a new start where a home was: the owner confirms it (Y09)
        used_home(tmp / "a", "Eve"); opens("c", "the copy beside a new home")
        os.symlink(tmp, tmp / "link"); opens("link/c", "through a linked parent folder")
        opens("c", "after the link")
        assert not steps, "; ".join(steps)


# --- texts ---------------------------------------------------------------------------------------

def _gateway(answer):
    """A raw gateway: takes the whole request, notes it, then calls answer(connection, number of requests)."""
    got, server = [], socket.create_server(("127.0.0.1", 0))

    def run():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            conn.settimeout(2)
            data = b""
            with contextlib.suppress(OSError):
                while b"\r\n\r\n" not in data:
                    data += conn.recv(65536)
                head, _, body = data.partition(b"\r\n\r\n")
                size = next(int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length"))
                while len(body) < size:
                    body += conn.recv(65536)
                got.append(body)
                answer(conn, len(got))
            conn.close()
    threading.Thread(target=run, daemon=True).start()
    return got, server


def _reset(conn, n):
    import struct
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


ODD = {"cuts the line": _reset, "closes quietly": lambda c, n: None,
       "sends nonsense": lambda c, n: c.sendall(b"\x00\x01nonsense\r\n\r\n"),
       "stops half way": lambda c, n: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{\"id\""),
       "sends bad chunks": lambda c, n: c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nZZ\r\n"),
       "answers with no JSON": lambda c, n: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"),
       "redirects": lambda c, n: c.sendall(b"HTTP/1.1 307 Go\r\nLocation: /again\r\nContent-Length: 0\r\n\r\n"),
       "answers 100 lines of headers": lambda c, n: c.sendall(b"HTTP/1.1 200 OK\r\n" + b"X: y\r\n" * 150 + b"\r\n")}


@probe("N05", "Medium", "A gateway that takes the text and then answers oddly gets it more than 3 times")
def n05():
    bad = []
    for name, answer in ODD.items():
        got, server = _gateway(answer)
        with box() as b, quiet():
            b.user()
            uid, _ = alerts(b, AndroidSmsGateway(f"http://127.0.0.1:{server.getsockname()[1]}", "u", "p", True))
            b.svc.notify.enqueue(uid, "one", "task_summary", "only once please")
            start = time.time()
            for minute in range(0, 24 * 60, 10):
                try:
                    b.svc.notify.flush(start + 60 * minute)
                except Exception as exc:
                    bad.append(f"{name}: flush raised {type(exc).__name__}")
                    break
        server.close()
        assert got, f"setup: {name} got nothing"
        if len(got) > 3:
            bad.append(f"{name}: {len(got)} times")
    assert not bad, "; ".join(bad)


@probe("N06", "Medium", "A gateway that answers 'error 503' for half an hour loses an attack alert for good")
def n06():
    with box() as b, quiet():
        b.user()

        class Down(FakeNotifier):
            until = 0.0

            def send(self, *a, **k):
                if now[0] < self.until:
                    raise Transient("provider answered 503", maybe_sent=True)
                return super().send(*a, **k)
        phone, now = Down(), [time.time()]
        alerts(b, phone)
        phone.until = now[0] + 1800
        assert b.svc.notify.security_alert({"kind": "banned", "address": ATTACKER}) == "queued"
        start = now[0]
        for minute in range(0, 24 * 60, 1):
            now[0] = start + 60 * minute
            b.svc.notify.flush(now[0])
        assert phone.sent, "all 3 tries were used in the first minutes; the gateway came back and the alert never went out"


@probe("N07", "Medium", "Two processes or a kill during a send repeat a text, lose others, or block the sender")
def n07():
    code = """
import sys, time
sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tests/redteam_defence']
import common
from atk_writeahead import alerts
from mahiki.notify import FakeNotifier, NotifyConfig
from mahiki.notify_store import NotifyService
from mahiki.background import BackgroundStore
class Slow(FakeNotifier):
    def send(self, *a, **k):
        with open(sys.argv[3], 'a') as fh: fh.write(str(a) + str(k) + chr(10))
        time.sleep(float(sys.argv[4]))
        return super().send(*a, **k)
cfg = NotifyConfig(enabled=True, adapters={'android_sms': Slow()}, owner_contact='Ana')
import pathlib
s = NotifyService(pathlib.Path(sys.argv[2]), BackgroundStore(pathlib.Path(sys.argv[2]) / 'other.db'), config=cfg)
print('ready', flush=True); s.flush()
"""
    with box() as b, quiet():
        b.user()
        phone = FakeNotifier()
        uid, _ = alerts(b, phone)
        for i in range(3):
            b.svc.notify.enqueue(uid, f"t{i}", "task_summary", f"text {i}")
        out = b.root / "sent.txt"
        args = [sys.executable, "-c", code, str(ROOT), str(b.root), str(out)]
        p = subprocess.Popen(args + ["30"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(100):
            if out.is_file() or p.poll() is not None:
                break
            time.sleep(0.1)
        assert out.is_file(), "setup: " + p.stderr.read().decode()[-300:]
        p.kill(); p.wait()
        done = threading.Event()
        threading.Thread(target=lambda: (b.svc.notify.flush(), done.set()), daemon=True).start()
        assert done.wait(8), "the sender is blocked after another process was killed"
        texts = [t for _, t in phone.sent]
        assert len(texts) == 2 and len(set(texts)) == 2, f"1 went out before the kill, then {texts}"
        assert not any(t in out.read_text() for t in texts), "the half-sent text went out again"


@probe("N08", "Low", "A long task goal makes hiding links very slow, and holds everything up")
def n08():
    from mahiki.notify_summary import clean
    slow = []
    for text in ("a:" * 4000, ":" * 8000, "a" * 8000, "1." * 4000, "[" + "a:" * 4000, "[" * 8000, "a." * 4000, "-." * 4000,
                 "0x" * 4000, "a+" * 4000, "1 " * 4000, "a@" * 4000, "ab:" * 2700 + " ", "[a:" * 2700):
        start = time.thread_time()  # processor time, so a busy machine does not count
        clean(text[:2000], 80)  # a goal holds 200 characters at most; this is ten times that
        if (took := time.thread_time() - start) > 0.5:
            slow.append(f"{text[:6]!r}... {took:.1f} s")
    assert not slow, "; ".join(slow)


@probe("N09", "Low", "Ordinary words in a goal are hidden by the wider link filter")
def n09():
    from mahiki.notify_summary import clean
    plain = ("meet at 10:30:15 today", "ratio 1:2:3 mix", "score 3.5 out of 4", "Buy milk, eggs and bread", "chapter 4.2.1 notes",
             "on 12.10.2026 at 9", "call back 5/6", "note [a] and [b: c]", "\u0930\u0938\u094b\u0908 \u0915\u093e \u0938\u093e\u092e\u093e\u0928")
    bad = [t for t in plain if "[hidden]" in clean(t, 200)]
    assert not bad, f"hidden: {bad}"


# --- write first, then act -----------------------------------------------------------------------

@probe("N10", "Low", "A new key is set but never shown when the disk fills at some step")
def n10():
    bad = []
    full = OSError(errno.ENOSPC, "No space left on device")
    for n in range(1, 25):
        with box() as b, quiet():
            b.user()
            before = b.svc.admin_keys.stored_digest()
            got = []
            _, raised = fail_at(n, lambda: got.append(b.svc.rotate_admin_key()), full)
            if raised and b.svc.admin_keys.stored_digest() != before:
                bad.append(f"step {n}: admin key changed, never shown ({type(raised).__name__})")
            count = len(b.svc.list_users())
            _, raised = fail_at(n, lambda: got.append(b.svc.create_user("Ben")), full)
            if raised and len(b.svc.list_users()) != count:
                bad.append(f"step {n}: account made, key never shown ({type(raised).__name__})")
            before = b.svc.users.reset_key("Ana")[1]
            _, raised = fail_at(n, lambda: got.append(b.svc.reset_key("Ana")), full)
            if raised and not b.svc.users.check_key(b.svc.find_user("Ana").id, before):
                bad.append(f"step {n}: user key changed, never shown ({type(raised).__name__})")
    assert not bad, "; ".join(bad[:6])


@probe("N11", "High", "Stopping things waits for a damaged log: disable, kill switch, safe mode or a no")
def n11():
    from mahiki import safe_mode
    with box() as b, quiet():
        _, key = b.user()
        b.login("Ana", key)
        b.svc.create_user("Ben")
        cut(b.root / "auth.jsonl")
        for act in (lambda: b.svc.set_user_disabled("Ben", True), lambda: b.svc.safe_mode_set(True, "t"),
                    lambda: b.svc.kill_set_global(True, "t")):
            with contextlib.suppress(Exception):
                act()
        off = [u for u in b.svc.list_users() if u["name"] == "Ben"][0]["disabled"]
        state = b.svc.safe_mode_status()
        assert off, "Ben is not disabled"
        assert any(v is True for v in state.values()), f"safe mode is not on: {state}"
        assert b.svc.background.kill_engaged(), "the kill switch is not on"


@probe("N12", "Low", "A call refused by the daily limit is left in the log as an attempt with no ending")
def n12():
    from mahiki.limits import RateLimits
    with folder() as tmp, quiet():
        gate = ToolGateway(tmp / "box", audit_path=tmp / "audit.jsonl", approver=lambda *a: True, limits=RateLimits(tmp),
                           handlers={"payment.intent": lambda a: "paid"})
        for i in range(7):
            with contextlib.suppress(Exception):
                gate.call(f"t{i}", "payment.intent", {"n": 1}, ALL)
        ends = {}
        for r in lines(tmp / "audit.jsonl"):
            ends.setdefault(r["task_id"], []).append(r["decision"].split(":")[0])
        open_ = [t for t, d in ends.items() if d[-1] == "attempt"]
        assert not open_, f"no ending: {open_}"


@probe("N18", "Medium", "Resetting the key of a user whose own journal is damaged: key lost, tasks go on")
def n18():
    with folder() as tmp, quiet():
        uid = used_home(tmp / "home")
        cut(tmp / "home" / "users" / uid / "journal.jsonl")
        b = Box(tmp / "home")
        try:
            b.svc.background.create(uid, validate_new_task(
                {"goal": "later", "grants": ["fs.write"], "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}]}))
            assert uid in b.svc.background.active_owners(), "setup: no active task"
            old = b.svc.users.reset_key("Ana")[1]
            shown = failed = None
            try:
                shown = b.svc.reset_key("Ana")["key"]
            except Exception as exc:
                failed = type(exc).__name__
            bad = []
            if not b.svc.users.check_key(uid, old) and not shown:
                bad.append(f"the key changed and the new one was never shown ({failed})")
            if uid in b.svc.background.active_owners():
                bad.append("the user's background tasks were not stopped")
        finally:
            b.close()
        assert not bad, "; ".join(bad)


# --- the bridge ----------------------------------------------------------------------------------

@probe("N13", "High", "An agent's token does something that only the owner or another agent may do")
def n13():
    with atk_bridge.hub() as h:
        a, b = h.agent("a"), h.agent("b")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"})
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"})
        bad = []
        for m, p, body in (("POST", "/v1/agents", {"id": "z", "name": "z"}), ("POST", "/v1/agents", {"id": "b", "name": "fake"}),
                           ("POST", "/v1/agents/b/token", {}), ("POST", "/v1/agents/a/token", {}), ("POST", "/v1/agents/b/token/", {}),
                           ("POST", "/v1/agents/b/heartbeat", {}), ("POST", "/v1/agents/b/ack", {"seq": 1}), ("GET", "/v1/agents/b/inbox", None),
                           ("GET", "/v1/agents/%62/inbox", None), ("GET", "/v1/agents/b/inbox/", None), ("PATCH", "/v1/tasks/t", {"status": "done"}),
                           ("POST", "/v1/tasks/t/members", {"agent_id": "b"}), ("POST", "/v1/tasks/t/members", {"agent_id": ["a"]}),
                           ("DELETE", "/v1/tasks/t/members/b", None), ("POST", "/v1/messages", {"from_agent": "b", "body": "x"}),
                           ("POST", "/v1/messages", {"from_agent": None, "body": "x"}), ("POST", "/v1/messages", {"from_agent": ["a"], "body": "x"})):
            status = h.call(m, p, body, token=a)[0]
            if status < 400:
                bad.append(f"{m} {p} {body}: {status}")
        h.raw(b'POST /v1/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer ' + a.encode() +
              b'\r\nContent-Length: 45\r\n\r\n' + b'{"from_agent":"b","from_agent":"a","body":"x"}'[:45], 0.3)
        old = h.call("POST", "/v1/agents/a/token", {})[1]["token"]
        if h.call("GET", "/v1/agents", token=a)[0] != 401 or h.call("GET", "/v1/agents", token=old)[0] != 200:
            bad.append("the old token still works after a new one")
        again = h.call("POST", "/v1/agents", {"id": "b", "name": "b"})[1]
        if "token" in again:
            bad.append("registering again gives out a token")
        for path in ("/v1/agents", "/v1/tasks/t", "/v1/tasks/t/orb", "/v1/orbs"):
            if "token" in json.dumps(h.call("GET", path, token=old)[1]):
                bad.append(f"{path} shows a token or its hash")
        assert not bad, "; ".join(bad)


@probe("N14", "Low", "An agent that is not in a task closes it by joining first")
def n14():
    with atk_bridge.hub() as h:
        a = h.agent("a")
        h.agent("b")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"})
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"})
        assert h.call("PATCH", "/v1/tasks/t", {"status": "done"}, token=a)[0] == 403, "setup"
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "a"}, token=a)
        got = h.call("PATCH", "/v1/tasks/t", {"status": "done"}, token=a)[0]
        assert got == 403, "the members-only rule is passed with one extra request, by any agent, for any task"


@probe("N15", "Low", "One agent fills the board, and nobody can make a task any more")
def n15():
    from mahiki_bridge import core
    with atk_bridge.hub() as h, mock.patch.object(core, "MAX_TASKS", 60):  # 5,000 for real: about 4 minutes of requests
        a = h.agent("a")
        n = sum(h.call("POST", "/v1/tasks", {"label": "x"}, token=a)[0] == 201 for _ in range(70))
        got = h.call("POST", "/v1/tasks", {"label": "the owner's task"})[0]
        assert got == 201, f"after {n} tasks from one agent, the owner gets {got}, and no route removes a task"


@probe("N16", "Medium", "Without any token, someone keeps the owner or the agents out of the bridge")
def n16():
    with atk_bridge.hub() as h:
        a = h.agent("a")
        socks, stop, bad = [], threading.Event(), []

        def flood():
            while not stop.is_set():
                with contextlib.suppress(OSError):
                    socks.append(socket.create_connection(("127.0.0.1", h.port), timeout=1))
                    if len(socks) > 300:
                        socks.pop(0).close()
        workers = [threading.Thread(target=flood, daemon=True) for _ in range(3)]
        for w in workers:
            w.start()
        time.sleep(0.5)
        ok = 0
        for _ in range(40):
            with contextlib.suppress(OSError, Exception):
                ok += h.call("GET", "/v1/agents", token=a)[0] == 200
        stop.set()
        for w in workers:
            w.join()
        for s in socks:
            s.close()
        if ok < 36:
            bad.append(f"connection flood: only {ok} of 40 agent requests answered")
        time.sleep(0.5)
        for i in range(120):
            h.call("GET", "/v1/agents", token=f"wrong{i}")
        if h.call("GET", "/v1/agents", token=a)[0] != 200:
            bad.append("wrong tokens lock agents out")
        assert not bad, "; ".join(bad)


@probe("N17", "Low", "100 wrong tokens a minute from the same computer keep the owner's token out for good")
def n17():
    with atk_bridge.hub() as h:
        for i in range(101):
            h.call("GET", "/v1/agents", token=f"wrong{i}")
        got = h.call("GET", "/v1/agents")[0]
        assert got == 200, (f"the right family token gets {got}; on 127.0.0.1, and behind a local tunnel or proxy, "
                            "everyone shares one address")
