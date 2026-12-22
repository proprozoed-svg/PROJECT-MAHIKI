"""Group M: floods that never finish a request, so nothing counts them (PR #34, written against 902256c3)."""
from __future__ import annotations

import contextlib
import io
import socket
import time

import atk_round18 as floods
from common import API, PROBES, box, probe, wait_for

PROBES.clear()  # the files imported for their helpers run as groups of their own
STRANGER = "127.0.5.1"
WARM_UP_S = 12  # by now each of the 60 addresses has opened about 80 connections without one whole request


def slow_visits(sends: bytes) -> tuple[int, int]:
    """Visitors who need 0.7 s to send their request, while 60 addresses open connections that never become a request."""
    whole, floods.HALF = floods.HALF, sends
    try:
        with box() as b, floods.Flood(b, 60, 4, 0.02):
            time.sleep(WARM_UP_S)
            return floods.home_visits(b, 8, 5, 0.7, [f"127.0.1.{n}" for n in range(1, 9)])
    finally:
        floods.HALF = whole


@probe("M01", "Medium", "A flood that never sends a whole request is never counted and shuts out slow visitors for as long as it lasts")
def m01():
    bad = []
    for what, sends in (("nothing sent", b""), ("headers without an end", f"GET {API}/health HTTP/1.1\r\nHost: loc".encode())):
        good, tries = slow_visits(sends)
        if good < tries * 0.95:
            bad.append(f"{what}: {good} of {tries} visits answered after {WARM_UP_S} s")
    assert not bad, "; ".join(bad)


@probe("M02", "Low", "A broken request line crashes its handler: no answer, not counted, and a console line each time")
def m02():
    noise = io.StringIO()
    with box() as b, contextlib.redirect_stderr(noise):
        first = b""
        for n in range(60):
            with socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(STRANGER, 0)) as s:
                s.sendall(b"G\r\n\r\n")
                with contextlib.suppress(OSError):
                    first = first or s.recv(200)
        wait_for(lambda: b.server.guard.banned_for(STRANGER) > 0, 10)  # a busy server may not have taken them all in yet
        wait_for(lambda: b.server._total == 0, 10)
        banned = b.server.guard.banned_for(STRANGER) > 0
    lines = noise.getvalue().count("failed:")
    assert first and banned and not lines, f"60 broken requests: answered {bool(first)}, address banned {banned}, {lines} console lines"
