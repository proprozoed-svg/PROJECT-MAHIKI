"""Group H: the HTTP layer. Request smuggling, slow clients, bad bodies."""
from __future__ import annotations

import socket
import threading
import time

from common import ATTACKER, box, probe

HOST = b"Host: 127.0.0.1\r\n"
INNER = b"GET /api/v1/me HTTP/1.1\r\n" + HOST + b"Connection: close\r\n\r\n"


def _answers(raw: bytes) -> int:
    return raw.count(b"HTTP/1.1 ")


@probe("H01", "High", "Request smuggling: a GET body is run as a second request")
def h01():
    with box() as b:
        out = b.raw(b"GET /api/v1/health HTTP/1.1\r\n" + HOST + b"Content-Length: %d\r\n\r\n" % len(INNER) + INNER)
        assert _answers(out) == 1, f"one request sent, {_answers(out)} answered"


@probe("H02", "High", "Request smuggling: a chunked body is run as a second request")
def h02():
    with box() as b:
        chunk = b"%x\r\n" % len(INNER) + INNER + b"\r\n0\r\n\r\n"
        out = b.raw(b"POST /api/v1/health HTTP/1.1\r\n" + HOST + b"X-Requested-With: mahiki\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n" + chunk)
        # The route itself is a 405 that closes; use a POST route that answers and stays open.
        _, key = b.user()
        token = b.login("Ana", key).encode()
        out = b.raw(b"POST /api/v1/conversations HTTP/1.1\r\n" + HOST + b"X-Requested-With: mahiki\r\n"
                    b"Authorization: Bearer " + token + b"\r\nTransfer-Encoding: chunked\r\n\r\n" + INNER)
        assert _answers(out) == 1, f"one chunked request sent, {_answers(out)} answered"


@probe("H03", "High", "Request smuggling: a negative Content-Length leaves the body behind")
def h03():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key).encode()
        out = b.raw(b"POST /api/v1/conversations HTTP/1.1\r\n" + HOST + b"X-Requested-With: mahiki\r\n"
                    b"Authorization: Bearer " + token + b"\r\nContent-Length: -1\r\n\r\n" + INNER)
        assert _answers(out) == 1, f"one request sent, {_answers(out)} answered"


@probe("H04", "High", "Request smuggling: two different Content-Length headers are accepted")
def h04():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key).encode()
        out = b.raw(b"POST /api/v1/conversations HTTP/1.1\r\n" + HOST + b"X-Requested-With: mahiki\r\n"
                    b"Authorization: Bearer " + token + b"\r\nContent-Length: 0\r\nContent-Length: %d\r\n\r\n"
                    % len(INNER) + INNER)
        assert b" 400 " in out.split(b"\r\n", 1)[0], out.split(b"\r\n", 1)[0].decode()


@probe("H05", "Medium", "One address can hold hundreds of server threads open")
def h05():
    with box() as b:
        base = threading.active_count()
        socks = []
        try:
            for _ in range(300):
                s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(ATTACKER, 0))
                s.sendall(b"GET /api/v1/health HTTP/1.1\r\n")
                socks.append(s)
            time.sleep(0.5)
            held = threading.active_count() - base
        finally:
            for s in socks:
                s.close()
        assert held <= 100, f"300 half-open requests from one address hold {held} threads"


@probe("H06", "Medium", "A slow drip of headers holds a thread past any deadline")
def h06():
    import mahiki.api as api
    old, api.Handler.timeout = api.Handler.timeout, 1  # scale: 1 s per read instead of 10
    try:
        with box() as b:
            s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(ATTACKER, 0))
            s.sendall(b"GET /api/v1/health HTTP/1.1\r\n")
            start, dropped = time.monotonic(), False
            try:
                while time.monotonic() - start < 6:
                    s.sendall(b"X-A: b\r\n")
                    time.sleep(0.4)
                    s.setblocking(False)
                    try:
                        dropped = s.recv(1) is not None
                        break
                    except BlockingIOError:
                        s.setblocking(True)
            except OSError:
                dropped = True
            s.close()
            assert dropped, "still served after 6x the socket timeout; the timeout is per read, not per request"
    finally:
        api.Handler.timeout = old


@probe("H07", "Low", "Odd but valid JSON makes the server answer 500")
def h07():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        bad = []
        cases = [("POST", "/login", b'{"name":"Ana","key":"\\ud800"}', None),
                 ("POST", "/chat", b'{"message":"hello \\ud800"}', token),
                 ("POST", "/login", b"[" * 15000, None),
                 ("PUT", "/settings", b'{"rules":"\\ud800"}', token),
                 ("POST", "/tasks", b'{"goal":"\\ud800","steps":[{"tool":"fs.read"}],"grants":["fs.read"]}', token)]
        for method, path, body, tok in cases:
            status, _ = b.call(method, path, body, token=tok)
            if status >= 500:
                bad.append(f"{path} {body[:24]!r} -> {status}")
        assert not bad, "; ".join(bad)


@probe("H08", "Medium", "Cross-site browser request or DNS rebinding gets through")
def h08():
    with box() as b:
        assert b.call("GET", "/health", Host="evil.example")[0] == 403
        assert b.call("POST", "/login", {"name": "a", "key": "b"}, X_Requested_With="nope")[0] == 403
        out = b.raw(b"GET /api/v1/health HTTP/1.1\r\n" + HOST + b"Origin: https://evil.example\r\nConnection: close\r\n\r\n")
        assert b"Access-Control" not in out
