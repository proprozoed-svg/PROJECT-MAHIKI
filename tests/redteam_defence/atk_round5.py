"""Group S: attacks on the round 4 fixes (written against b47143dc)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from common import Box, box, probe, set_aside
from mahiki import chainlog, journal
from mahiki.chainlog import ChainLog, verify_log
from mahiki.journal import Journal, head_path, verify


class PowerCut(BaseException):
    """Not an Exception, so no handler in the code under test can swallow it."""


def _crash_at(n: int, action) -> bool:
    """Run action and stop it just before its n-th file operation. False when it finished before that."""
    count = [0]

    def wrap(real):
        def inner(*a, **k):
            count[0] += 1
            if count[0] == n:
                raise PowerCut
            return real(*a, **k)
        return inner
    with mock.patch.object(os, "replace", wrap(os.replace)), mock.patch.object(os, "fsync", wrap(os.fsync)), \
            mock.patch.object(Path, "write_text", wrap(Path.write_text)), mock.patch.object(Path, "unlink", wrap(Path.unlink)):
        try:
            action()
        except PowerCut:
            return True
    return False


def _legacy(path: Path) -> None:
    """A log as the version before signing wrote it: plain head, no key."""
    prev = "0" * 64
    for seq in (1, 2, 3):
        line = json.dumps({"seq": seq, "ts": 1.0, "who": "u", "event": "login_ok", "prev": prev}, sort_keys=True)
        prev = hashlib.sha256(line.encode()).hexdigest()
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    head_path(path).write_text(json.dumps({"seq": 3, "hash": prev}))


def _crash_everywhere(write, check, prepare) -> list[str]:
    bad = []
    for n in range(1, 30):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.jsonl"
            prepare(path)
            if not _crash_at(n, lambda: write(path)):
                return bad
            try:
                write(path)
                if not check(path)[0]:
                    bad.append(f"cut {n}: verify fails")
            except Exception as exc:
                bad.append(f"cut {n}: {type(exc).__name__}")
    raise RuntimeError("the action never finished")


@probe("S01", "High", "A power cut at some other step of a log write still locks users out")
def s01():
    def write(path):
        Journal(path).append("u", "login_ok")
    bad = [f"{name}: {b}" for name, prep in (("first write", lambda p: None), ("later write", write), ("upgrade", _legacy))
           for b in _crash_everywhere(write, verify, prep)]
    assert not bad, "; ".join(bad)


@probe("S02", "High", "A power cut at some other step of an audit write still stops tools")
def s02():
    def write(path):
        ChainLog(path).append({"tool": "x"})
    bad = [f"{name}: {b}" for name, prep in (("first write", lambda p: None), ("later write", write))
           for b in _crash_everywhere(write, verify_log, prep)]
    assert not bad, "; ".join(bad)


@probe("S03", "High", "Moving or renaming the data folder locks every user out")
def s03():
    with tempfile.TemporaryDirectory() as tmp:
        b = Box(Path(tmp) / "home")
        _, key = b.user()
        b.login("Ana", key)
        b.close()
        shutil.move(str(Path(tmp) / "home"), str(Path(tmp) / "new-place"))
        b = Box(Path(tmp) / "new-place")
        status = b.call("POST", "/login", {"name": "Ana", "key": key})[0]
        b.close()
        assert status == 200, f"same data in a new folder: a correct login gives {status}"


@probe("S04", "High", "Restoring the data on a new computer locks every user out")
def s04():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "home"
        b = Box(root)
        _, key = b.user()
        token = b.login("Ana", key)
        b.call("POST", "/chat", {"message": "write a python function"}, token=token)
        b.close()
        with mock.patch.dict(os.environ, {"MAHIKI_AUDIT_KEY": f"{tmp}/other/audit.key", "MAHIKI_CREDIT_KEY": f"{tmp}/other/credit.key"}):
            b = Box(root)
            status, body = b.call("POST", "/login", {"name": "Ana", "key": key})
            chat = None
            if status == 200:
                chat = b.call("POST", "/chat", {"message": "write a python function"}, token=body["token"])[1]["state"]
            b.close()
        assert status == 200 and chat == "done", f"login gives {status}, a tool call ends as {chat}"


@probe("S05", "High", "A damaged log file (empty head after a power cut) locks every user out for good")
def s05():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)
        head_path(b.root / "auth.jsonl").write_text("")
        got = [b.call("POST", "/login", {"name": "Ana", "key": key})[0] for _ in range(2)]
        assert got[-1] == 200, f"correct logins answer {got}"


@probe("S06", "Medium", "Every log write reads the whole log, so a big log slows every login")
def s06():
    with tempfile.TemporaryDirectory() as tmp:
        cost = {}
        for lines in (100, 60_000):
            path = Path(tmp) / f"{lines}.jsonl"
            prev, out = "0" * 64, []
            for seq in range(1, lines + 1):
                line = json.dumps({"seq": seq, "ts": 1.0, "who": "anon:0123456789ab", "event": "login_failed",
                                   "reason": "wrong name or key", "prev": prev}, sort_keys=True)
                prev = hashlib.sha256(line.encode()).hexdigest()
                out.append(line)
            path.write_text("\n".join(out) + "\n")
            head_path(path).write_text(json.dumps({"seq": lines, "hash": prev}))
            j = Journal(path)
            j.append("u", "x")
            times = []
            for _ in range(9):
                start = time.perf_counter()
                j.append("u", "x")
                times.append(time.perf_counter() - start)
            cost[lines] = sorted(times)[4] * 1000
        assert cost[60_000] < 5 * cost[100] + 5, \
            f"one write takes {cost[100]:.1f} ms with 100 lines and {cost[60_000]:.0f} ms with 60,000, under the lock all logins share"


@probe("S07", "Medium", "A dozen addresses holding idle connections shut everyone else out")
def s07():
    with box() as b:
        socks = []
        try:
            for i in range(240):
                s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(f"127.0.3.{i % 12 + 1}", 0))
                s.sendall(b"GET / HTTP/1.1\r\n")
                socks.append(s)
            time.sleep(1.0)
            got = {}
            for who, src in (("family member", "127.0.0.3"), ("server's own machine", "127.0.0.1")):
                try:
                    got[who] = b.call("GET", "/health", src=src)[0]
                except OSError as exc:
                    got[who] = type(exc).__name__
        finally:
            for s in socks:
                s.close()
        assert set(got.values()) == {200}, f"with 240 idle connections from 12 addresses: {got}"


@probe("S08", "Medium", "Cutting the audit log and deleting its head hides the cut")
def s08():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.jsonl"
        for i in range(10):
            ChainLog(path).append({"tool": "x", "n": i})
        path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
        chainlog._head_path(path).unlink()
        before = verify_log(path)[0]
        try:
            ChainLog(path).append({"tool": "y"})
            after = verify_log(path)[0] and not set_aside(path)
        except Exception:
            after = False
        assert not before and not after, f"7 of 10 lines cut: verify says intact={before}, and after one more write intact={after}"
