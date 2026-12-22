"""Group I: connection floods and the server lock (PR #34, written against cee76bce)."""
from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import threading
import time

from atk_round16 import armed_home
from atk_round17 import serving
from atk_writeahead import folder
from common import API, PROBES, ROOT, box, probe, wait_for
from mahiki.api import MAX_CONNECTIONS_OUTSIDE

PROBES.clear()  # the files imported for their helpers run as groups of their own
HALF = f"POST {API}/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nContent-Length: 50\r\n\r\n".encode()


class Flood:
    """Many addresses that each keep a few half-sent requests open and reopen them all the time."""

    def __init__(self, b, addresses, each, pause):
        self.b, self.each, self.pause, self.opened, self.stop = b, each, pause, 0, threading.Event()
        self.names = [f"127.0.{5 + n // 200}.{n % 200 + 1}" for n in range(addresses)]
        self.threads = [threading.Thread(target=self.work, args=(self.names[i::8],), daemon=True) for i in range(8)]

    def work(self, names):
        held = {n: [] for n in names}
        while not self.stop.is_set():
            for name in names:
                if len(held[name]) >= self.each:
                    held[name].pop(0).close()
                with contextlib.suppress(OSError):
                    s = socket.create_connection(("127.0.0.1", self.b.port), timeout=5, source_address=(name, 0))
                    s.sendall(HALF)
                    held[name].append(s)
                    self.opened += 1
                time.sleep(self.pause)
                if self.stop.is_set():
                    break
        for socks in held.values():
            for s in socks:
                s.close()

    def __enter__(self):
        for t in self.threads:
            t.start()
        full, end = 0, time.monotonic() + 20
        while full < 20 and time.monotonic() < end:  # the attack only means something while the server has no free place
            full += self.b.server._outside >= MAX_CONNECTIONS_OUTSIDE
            time.sleep(0.02)
        if full < 20:
            self.stop.set()
            raise RuntimeError("setup: this machine is too slow or too busy for the flood to fill the server")
        return self

    def __exit__(self, *exc):
        self.stop.set()
        for t in self.threads:
            t.join(10)
        wait_for(lambda: self.b.server._total == 0, 10)  # nothing may still write when the folder is removed


def visit(b, src, delay):
    """One request from a phone on a slow line: some time passes between connecting (and TLS) and the request."""
    try:
        with socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(src, 0)) as s:
            time.sleep(delay)
            s.sendall(f"GET {API}/health HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nConnection: close\r\n\r\n".encode())
            s.settimeout(5)
            return b" 200 " in s.recv(200)
    except OSError:
        return False


def home_visits(b, phones, rounds, delay, srcs):
    good, lock = [0], threading.Lock()

    def phone(i):
        for _ in range(rounds):
            ok = visit(b, srcs[i % len(srcs)], delay)
            with lock:
                good[0] += ok
    threads = [threading.Thread(target=phone, args=(i,)) for i in range(phones)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return good[0], phones * rounds


@probe("I01", "Medium", "Many addresses with 4 connections each push out a home where several phones share one address")
def i01():
    with box() as b, Flood(b, 60, 4, 0.02):
        good, tries = home_visits(b, 8, 10, 0.3, ["127.0.0.3"])
    assert good >= tries * 0.95, f"{good} of {tries} visits answered; an address with 5 unread requests always gives way first"
    # On a busy machine the flood is too slow to show it, so the rule itself is asked too: who gives way?
    now = time.monotonic()
    pool = [{"key": f"127.0.5.{n % 43}", "since": now - 4 + n / 100} for n in range(172)]
    pool += [{"key": "home", "since": now - 0.2} for _ in range(8)]
    assert b.server._gives_way(pool)["key"] != "home", "a home with 8 fresh requests gives way before 172 older half-sent ones"


@probe("I02", "Medium", "The same flood shuts out single visitors with an address each")
def i02():
    with box() as b, Flood(b, 60, 4, 0.02):
        good, tries = home_visits(b, 8, 10, 0.3, [f"127.0.1.{n}" for n in range(1, 9)])
    assert good >= tries * 0.95, f"{good} of {tries} visits answered"


@probe("I03", "Medium", "A few addresses with 20 connections each shut out a home or a single visitor")
def i03():
    bad = []
    for what, srcs in (("one home", ["127.0.0.3"]), ("single visitors", [f"127.0.1.{n}" for n in range(1, 9)])):
        with box() as b, Flood(b, 12, 20, 0.02):
            good, tries = home_visits(b, 8, 10, 0.3, srcs)
        if good < tries * 0.95:
            bad.append(f"{what}: {good} of {tries}")
    assert not bad, "; ".join(bad)


@probe("I04", "Medium", "Two servers run on one data folder, or the second one hangs")
def i04():
    with folder() as tmp:
        home, _ = armed_home(tmp)
        with serving(home) as p:
            start = time.monotonic()
            got = subprocess.run([sys.executable, "-m", "mahiki", "serve", "--port", "0"], cwd=ROOT, capture_output=True, text=True,
                                 timeout=30, env={**os.environ, "MAHIKI_HOME": str(home), "PYTHONPATH": str(ROOT)})
            took = time.monotonic() - start
            assert got.returncode == 2 and "Refusing" in got.stdout and took < 15 and p.poll() is None, (got.returncode, got.stdout, took)
