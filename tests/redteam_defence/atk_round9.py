"""Group V: attacks on the U01 fix (written against 77733ce4)."""
from __future__ import annotations

import socket
import threading
import time

from common import ATTACKER, box, probe, wait_for

HEAD = "{} /api/v1{} HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Requested-With: mahiki\r\nContent-Length: {}\r\n{}\r\n"


def cut_off(b, src, sent=b"", path="/login", method="POST", length=50, extra=""):
    """Send headers and part of a body, then stop sending. Returns the whole answer."""
    with socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(src, 0)) as s:
        s.sendall(HEAD.format(method, path, length, extra).encode() + sent)
        s.shutdown(socket.SHUT_WR)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
        return out


@probe("V01", "Low", "One cut-off request counts as two refusals, so a bad phone signal is banned twice as fast")
def v01():
    with box() as b:
        real, seen = b.server.guard.refused, []

        def spy(address, status):
            seen.append((address, status))
            return real(address, status)
        b.server.guard.refused = spy
        assert b"408" in cut_off(b, "127.0.0.3").split(b"\r\n")[0], "setup: no 408"
        wait_for(lambda: len(seen) > 1, 0.5)
        hits = [s for s in seen if s == ("127.0.0.3", 408)]
        done = 0
        while done < 60 and b"408" in cut_off(b, ATTACKER).split(b"\r\n")[0]:
            done += 1
        assert len(hits) == 1, f"one cut-off request was counted {len(hits)} times; banned after {done} (limit is 40)"


@probe("V02", "Medium", "A cut-off body is run as if it were complete")
def v02():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        body = b'{"engaged": true}'
        for sent, length in ((b"", 17), (body, 60), (body[:-1], 17)):
            answer = cut_off(b, "127.0.0.3", sent, "/kill-switch", "PUT", length, f"Authorization: Bearer {token}\r\n")
            assert b"408" in answer.split(b"\r\n")[0], answer[:80]
            assert not b.svc.kill_status()["engaged"], f"ran with {len(sent)} of {length} bytes"


@probe("V03", "Medium", "An honest login whose body arrives late is refused")
def v03():
    with box() as b:
        _, key = b.user()
        body = ('{"name": "Ana", "key": "%s"}' % key).encode()
        with socket.create_connection(("127.0.0.1", b.port), timeout=8, source_address=("127.0.0.3", 0)) as s:
            extra = f"X-Device-Key: {b.device()['X-Device-Key']}\r\n"  # the combined server takes registered devices only
            s.sendall(HEAD.format("POST", "/login", len(body), extra).encode())
            for part in (body[:10], body[10:]):
                time.sleep(1.5)
                s.sendall(part)
            answer = s.recv(65536)
        assert b" 200 " in answer.split(b"\r\n")[0], answer[:80]


@probe("V04", "Medium", "A dozen addresses that keep reopening body-less requests shut a visitor out")
def v04():
    with box() as b:
        stop, opened = threading.Event(), []

        def flood(n):
            held = []
            while not stop.is_set():
                try:
                    s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(f"127.0.4.{n}", 0))
                    s.sendall(HEAD.format("POST", "/login", 50, "").encode())
                    held.append(s)
                    opened.append(1)
                except OSError:
                    pass
                if len(held) > 25:
                    held.pop(0).close()
                time.sleep(0.05)
            for s in held:
                s.close()
        threads = [threading.Thread(target=flood, args=(n,), daemon=True) for n in range(1, 13)]
        for t in threads:
            t.start()
        time.sleep(1.5)
        good, tries = 0, 50
        for _ in range(tries):
            try:
                good += b.call("GET", "/health", src="127.0.0.3")[0] == 200
            except OSError:
                pass
            time.sleep(0.1)
        stop.set()
        for t in threads:
            t.join(5)
        assert len(opened) > 240, f"setup: only {len(opened)} opened"
        assert good >= tries * 0.95, f"{good} of {tries} visits answered while {len(opened)} requests were opened"


@probe("V05", "Medium", "Cut-off requests are never counted, so they can be repeated without a ban")
def v05():
    with box() as b:
        for n in range(60):
            if b"429" in cut_off(b, ATTACKER).split(b"\r\n")[0]:
                return
        raise AssertionError("60 cut-off requests and no ban")
