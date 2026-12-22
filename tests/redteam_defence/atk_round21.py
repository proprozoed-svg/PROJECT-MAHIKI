"""Group B: held connections in both directions (PR #34, written against 713389c4)."""
from __future__ import annotations

import contextlib
import socket
import threading
import time

import atk_round18 as floods
from common import API, PROBES, box, probe

PROBES.clear()  # the files imported for their helpers run as groups of their own
WHOLE = f"GET {API}/health HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n\r\n".encode()


def second_request(b, src):
    """An app that keeps its connection: one request, its answer, then a second one that takes 0.3 s to arrive."""
    try:
        with socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(src, 0)) as s:
            s.sendall(WHOLE)
            if b" 200 " not in s.recv(2000):
                return False
            s.sendall(WHOLE[:20])
            time.sleep(0.3)
            s.sendall(WHOLE[20:])
            return b" 200 " in s.recv(2000)
    except OSError:
        return False


@probe("B01", "Low", "During a flood, an app that sends its next request on the same connection is cut off")
def b01():
    before, floods.HALF = floods.HALF, b""
    try:
        with box() as b, floods.Flood(b, 60, 4, 0.02):
            time.sleep(12)
            good = sum(second_request(b, f"127.0.1.{n % 8 + 1}") for n in range(20))
    finally:
        floods.HALF = before
    assert good >= 19, f"{good} of 20 second requests answered"


@probe("B02", "Medium", "Clients that ask for many answers and never read them hold every place, since an answer is never cut off")
def b02():
    bad = []
    for addresses, each in ((60, 3), (10, 18)):
        with box() as b:
            held = []

            def hold(n, each=each, held=held, port=b.port):
                for _ in range(each):
                    s = socket.socket()
                    held.append(s)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
                    s.settimeout(3)
                    with contextlib.suppress(OSError):
                        s.bind((f"127.0.5.{n}", 0))
                        s.connect(("127.0.0.1", port))
                        s.sendall(WHOLE * (500 // each))
            threads = [threading.Thread(target=hold, args=(n,)) for n in range(1, addresses + 1)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            time.sleep(10)
            good, tries = floods.home_visits(b, 8, 5, 0.3, [f"127.0.1.{n}" for n in range(1, 9)])
            for s in held:
                s.close()
        if good < tries * 0.95:
            bad.append(f"{addresses} addresses with {each} each: {good} of {tries} visits answered")
    assert not bad, "; ".join(bad)
