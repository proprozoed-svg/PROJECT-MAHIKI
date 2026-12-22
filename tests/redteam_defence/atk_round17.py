"""Group J: attacks on the round 16 fixes, with a real `mahiki serve` (PR #34, written against 9932ec21)."""
from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

from atk_round16 import armed_home, command, switched_on
from atk_writeahead import cut, folder, quiet
from common import ATTACKER, PROBES, ROOT, Box, box, probe
from mahiki.serverlock import DataLock, LockHeld, seems_in_use

PROBES.clear()  # the files imported for their helpers run as groups of their own
NOTE = "no running server"


@contextlib.contextmanager
def serving(home):
    """A real server process on this folder."""
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = 20000 + s.getsockname()[1] % 10000  # below the range that outgoing connections take their ports from
    p = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(port)], cwd=ROOT, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, env={**os.environ, "MAHIKI_HOME": str(home), "PYTHONPATH": str(ROOT)})
    try:
        for _ in range(200):
            if p.poll() is not None:
                raise RuntimeError("setup: " + p.stdout.read().decode()[-300:])
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            time.sleep(0.1)
        yield p
    finally:
        p.terminate()
        p.wait(20)


@probe("J01", "High", "With a real server, `kill on` or `safe-mode on` misses it, or says that it found none")
def j01():
    bad = []
    with folder() as tmp:
        home, _ = armed_home(tmp)
        os.symlink(tmp, tmp / "link")
        with serving(home) as p:
            for path in (home, str(home) + "/", tmp / "home" / ".." / "home", tmp / "link" / "home"):
                for args in (("kill", "on"), ("safe-mode", "on")):
                    code, out = command(path, *args)
                    kill, safe, active = switched_on(home)
                    if code or " ON" not in out or not (kill and not active if args[0] == "kill" else safe):
                        bad.append(f"{path} {args[0]}: {code} {out[-100:]}")
                    if NOTE in out:
                        bad.append(f"{path} {args[0]}: says that no server was found")
                    off = command(path, args[0], "off")
                    if off[0]:
                        bad.append(f"{path} {args[0]} off: {off[1][-100:]}")
            if p.poll() is not None:
                bad.append("the server ended")
    assert not bad, "; ".join(bad)


@probe("J02", "Medium", "`kill on` or `safe-mode on` aimed at the wrong folder sounds as if the server had stopped")
def j02():
    bad = []
    with folder() as tmp:
        home, _ = armed_home(tmp)
        shutil.copytree(home, tmp / "old copy")
        (tmp / "empty").mkdir()
        (tmp / "file").write_text("x")
        with serving(home):
            for name in ("missing", "empty", "file", "home/users", "old copy"):
                for args in (("kill", "on"), ("kill", "off"), ("kill", "status"), ("safe-mode", "on")):
                    before = sorted(str(p) for p in tmp.rglob("*") if name in str(p))
                    code, out = command(tmp / name, *args)
                    if str(tmp / name) not in out:
                        bad.append(f"{name} {' '.join(args)}: the folder is not named")
                    if args[1] == "on" and name == "old copy" and NOTE not in out:
                        bad.append(f"{name} {args[0]}: no warning")
                    if name != "old copy" and (code == 0 or " ON" in out):
                        bad.append(f"{name} {' '.join(args)}: {code}, {out[-80:]}")
                    if name != "old copy" and before != sorted(str(p) for p in tmp.rglob("*") if name in str(p)):
                        bad.append(f"{name} {' '.join(args)}: files were made")
            if switched_on(home)[0]:
                bad.append("the real server's switch moved")
    assert not bad, "; ".join(bad[:5])


@probe("J03", "Low", "A server that starts while `kill on` looks for one is refused")
def j03():
    with folder() as tmp:
        home = tmp / "home"
        home.mkdir()
        DataLock(home).acquire().release()  # the lock file exists from an earlier run
        stop, refused = threading.Event(), 0

        def look():
            while not stop.is_set():
                seems_in_use(home)
                time.sleep(0.001)
        t = threading.Thread(target=look)
        t.start()
        try:
            for _ in range(2000):
                try:
                    DataLock(home).acquire().release()
                except LockHeld:
                    refused += 1
        finally:
            stop.set()
            t.join()
        assert not refused, (f"{refused} of 2000 starts were refused with 'another MAHIKI process is using this data folder', "
                             "though none was; the look takes the lock itself")


@probe("J04", "Medium", "The phone of a disabled account gets the whole home address banned, and the family with it")
def j04():
    with box() as b, quiet():
        b.user("Off")
        _, key = b.user("Ben")
        old = {"X_Device_Key": b.svc.add_device("Off", "old phone")["key"]}
        ben = {"X_Device_Key": b.svc.add_device("Ben", "ben phone")["key"]}
        status, got = b.call("POST", "/login", {"name": "Ben", "key": key}, src=ATTACKER, **ben)
        assert status == 200, "setup"
        b.svc.set_user_disabled("Off", True)
        for _ in range(100):
            b.call("GET", "/me", src=ATTACKER, **old)
        now = b.call("GET", "/me", src=ATTACKER, token=got["token"], **ben)[0]
        again = b.call("POST", "/login", {"name": "Ben", "key": key}, src=ATTACKER, **ben)[0]
        assert (now, again) == (200, 200), f"Ben, signed in on the same network, gets {now}, and a new login {again}"


@probe("J05", "Low", "With a damaged journal, stopping your own tasks leaves some or miscounts them")
def j05():
    with folder() as tmp, quiet():
        home, uid = armed_home(tmp)
        cut(home / "users" / uid / "journal.jsonl")
        b = Box(home)
        try:
            user = b.svc.find_user("Ana")
            stopped = b.svc.stop_my_tasks(user)
            again = b.svc.stop_my_tasks(user)
            active = uid in b.svc.background.active_owners()
        finally:
            b.close()
        assert (stopped, again, active) == (1, 0, False), f"stopped {stopped}, then {again}, active: {active}"
