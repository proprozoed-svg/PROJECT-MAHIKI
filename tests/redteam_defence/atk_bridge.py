"""Group Z: attacks on the agent bridge (bridge/, written against 0016800b)."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

from common import ROOT, probe

sys.path.insert(0, str(ROOT / "bridge"))
from mahiki_bridge import Bridge, build_server  # noqa: E402

TOKEN = "bridge-token-0123456789"


class Hub:
    def __init__(self, path):
        self.bridge = Bridge(str(path))
        self.server = build_server(self.bridge, TOKEN, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def call(self, method, path, body=None, token=TOKEN, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            data = body if isinstance(body, bytes) else None if body is None else json.dumps(body).encode()
            conn.request(method, path, body=data, headers={"Authorization": "Bearer " + token} if token else {})
            resp = conn.getresponse()
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, raw
        finally:
            conn.close()

    def agent(self, name):
        """Register an agent and return its own token (the bridge gives each one its own since round 12)."""
        return self.call("POST", "/v1/agents", {"id": name, "name": name})[1].get("token", TOKEN)

    def raw(self, data, wait=1.0):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(data)
            s.settimeout(wait)
            out = b""
            with contextlib.suppress(OSError):
                while chunk := s.recv(65536):
                    out += chunk
            return out


@contextlib.contextmanager
def hub():
    with tempfile.TemporaryDirectory() as tmp:
        h = Hub(Path(tmp) / "bridge.db")
        try:
            yield h
        finally:
            h.server.shutdown()
            h.server.server_close()
            h.bridge.close()


@probe("Z01", "High", "A route answers without the token, or with a wrong, empty or odd one")
def z01():
    from mahiki_bridge.server import ROUTES
    with hub() as h:
        bad = []
        for method, pattern, _ in ROUTES:
            path = pattern.replace("([^/]+)", "x")
            for token in (None, "", TOKEN[:-1], TOKEN + "x", TOKEN.upper()):
                if h.call(method, path, {} if method != "GET" else None, token=token)[0] != 401:
                    bad.append(f"{method} {path} with {token!r}")
        for head in (b"Authorization: Bearer \xff\xfe", b"Authorization: bearer " + TOKEN.encode(),
                     b"Authorization: Bearer x\r\nAuthorization: Bearer " + TOKEN.encode()):
            out = h.raw(b"GET /v1/agents HTTP/1.1\r\nHost: x\r\n" + head + b"\r\n\r\n", 0.4)
            if b" 401 " not in out.split(b"\r\n")[0]:
                bad.append(f"{head[:40]!r}: {out[:30]!r}")
        assert not bad, "; ".join(bad)


@probe("Z02", "Low", "The token can be guessed without any limit or delay")
def z02():
    with hub() as h:
        start = time.monotonic()
        got = [h.call("GET", "/v1/agents", token=f"guess-{i:020d}")[0] for i in range(500)]
        took = time.monotonic() - start
        assert 429 in got, f"500 wrong tokens in {took:.1f} s, every one answered 401, nothing logged"


@probe("Z03", "Medium", "Connections that send nothing, with no token, hold threads without a cap")
def z03():
    with hub() as h:
        before, socks = threading.active_count(), []
        try:
            for _ in range(400):
                socks.append(socket.create_connection(("127.0.0.1", h.port), timeout=5))
            time.sleep(1)
            held = threading.active_count() - before
            assert held <= 250, f"400 silent connections hold {held} threads"
        finally:
            for s in socks:
                s.close()


@probe("Z04", "Medium", "A slow drip of headers holds a connection for as long as the sender likes")
def z04():
    from mahiki_bridge import server as mod
    with hub() as h:
        h.server.RequestHandlerClass.timeout = 1  # 30 in production; the drip below stays under it the same way
        s = socket.create_connection(("127.0.0.1", h.port), timeout=5)
        try:
            s.sendall(b"GET /v1/health HTTP/1.1\r\n")
            start = time.monotonic()
            while time.monotonic() - start < 6:
                time.sleep(0.4)
                try:
                    s.sendall(b"X")
                    s.setblocking(False)
                    try:
                        if s.recv(1) == b"":
                            return
                    except BlockingIOError:
                        pass
                    s.setblocking(True)
                except OSError:
                    return
            raise AssertionError(f"still open after 6 read timeouts (that is {6 * mod.SOCKET_TIMEOUT_S} s in production), no token needed")
        finally:
            s.close()


@probe("Z05", "Low", "Hidden second requests, odd methods or framing reach a route")
def z05():
    with hub() as h:
        h.call("POST", "/v1/agents", {"id": "a", "name": "A"})
        inner = (b"POST /v1/agents HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode() +
                 b"\r\nContent-Length: 28\r\n\r\n" + b'{"id":"smuggled","name":"S"}')
        auth = b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
        for first in (b"HEAD /v1/agents", b"OPTIONS /v1/agents", b"GET /v1/health", b"GET /v1/agents", b"DELETE /v1/tasks/x/members/y",
                      b"POST /v1/nope", b"PUT /v1/agents", b"TRACE /"):
            for extra in (b"Content-Length: %d\r\n" % len(inner), b"Content-Length: +%d\r\n" % len(inner),
                          b"Content-Length : %d\r\n" % len(inner), b"Transfer-Encoding: chunked\r\n"):
                h.raw(first + b" HTTP/1.1\r\nHost: x\r\n" + auth + extra + b"\r\n" + inner, 0.15)
                ids = {a["id"] for a in h.call("GET", "/v1/agents")[1]["agents"]}
                assert "smuggled" not in ids, f"{first!r} {extra!r}"


@probe("Z06", "Medium", "Bad input gives a 500, or poisons what others read")
def z06():
    with hub() as h:
        mine = h.agent("a")
        h.agent("b")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"})
        odd = [None, True, 0, -1, 10 ** 30, 1.5, "", "x" * 9000, "\x00", "\u202e", [], {}, [[]], {"a": {}}]
        bad = []
        for value in odd:
            tries = [("POST", "/v1/agents", {"id": value, "name": value, "capabilities": value, "role": value}),
                     ("POST", "/v1/agents/a/heartbeat", {"state": value, "activity": value}), ("POST", "/v1/agents/a/ack", {"seq": value}),
                     ("POST", "/v1/tasks", {"id": value, "label": value, "goal": value}), ("PATCH", "/v1/tasks/t", {"status": value}),
                     ("POST", "/v1/tasks/t/members", {"agent_id": value, "role": value}),
                     ("POST", "/v1/messages", {"from_agent": "a", "body": value, "to_agent": value, "kind": value}),
                     ("POST", "/v1/messages", {"from_agent": "a", "body": value})]
            bad += [f"{m} {p} {str(value)[:20]!r}" for m, p, body in tries for t in (TOKEN, mine)
                    if h.call(m, p, body, token=t)[0] >= 500]
        for path in ("/v1/agents/a/inbox?limit=" + "9" * 5000, "/v1/agents/a/inbox?limit=%00", "/v1/agents/a/inbox?" + "a=1&" * 3000,
                     "/v1/tasks?status=%ff", "/v1/tasks/%00", "/v1/agents/../agents", "//v1/agents", "/v1/agents/a%2Finbox"):
            bad += [f"GET {path[:40]}"] if h.call("GET", path)[0] >= 500 else []
        for path in ("/v1/agents", "/v1/tasks", "/v1/orbs?include_closed=1", "/v1/agents/b/inbox"):
            bad += [f"afterwards GET {path}"] if h.call("GET", path)[0] != 200 else []
        assert not bad, "; ".join(bad)


@probe("Z07", "Low", "A name or activity can carry hidden or direction-changing characters into the task screen")
def z07():
    with hub() as h:
        bad = []
        for what, value in (("right-to-left override", "\u202egpj.exe"), ("zero-width", "Ma\u200bhiki"), ("escape code", "\x1b[2J"), ("line break", "a\nb")):
            if h.call("POST", "/v1/agents", {"id": "a", "name": value})[0] == 201:
                bad.append(what)
        assert not bad, f"accepted in a name that people will read: {', '.join(bad)}"


@probe("Z08", "Medium", "The database or its side files can be read by other accounts, or are placed through a link")
def z08():
    with hub() as h:
        h.call("POST", "/v1/agents", {"id": "a", "name": "A"})
        folder = Path(h.bridge._db.execute("PRAGMA database_list").fetchone()[2]).parent
        loose = [f"{p.name} {p.stat().st_mode & 0o777:o}" for p in folder.iterdir() if p.stat().st_mode & 0o077]
        assert not loose, ", ".join(loose)


@probe("Z09", "Low", "Messages can fill the disk: no cap on how many are kept")
def z09():
    with hub() as h:
        mine = h.agent("a")
        body = {"from_agent": "a", "body": "x" * 8000}
        got = [h.call("POST", "/v1/messages", body, token=mine)[0] for _ in range(300)]
        folder = Path(h.bridge._db.execute("PRAGMA database_list").fetchone()[2]).parent
        size = sum(p.stat().st_size for p in folder.iterdir())
        assert 429 in got or 507 in got, f"300 messages took {size // 1024} KB, none refused, and none is ever removed"


@probe("Z10", "Medium", "One agent can speak, read or mark messages as read in another agent's name")
def z10():
    with hub() as h:
        a, b, c = (h.agent(i) for i in "abc")
        assert h.call("POST", "/v1/messages", {"from_agent": "a", "to_agent": "b", "body": "stop the deploy"}, token=a)[0] == 201
        for token in (c, TOKEN):  # another agent, and the family token
            h.call("POST", "/v1/agents/b/ack", {"seq": 1}, token=token)
            h.call("POST", "/v1/messages", {"from_agent": "a", "to_agent": "b", "body": "go on"}, token=token)
        seen = [m["body"] for m in h.call("GET", "/v1/agents/b/inbox", token=b)[1]["messages"]]
        assert "go on" not in seen, "c spoke as a"
        assert h.call("GET", "/v1/agents/b/inbox", token=c)[0] == 403 or c == TOKEN, "c read b's messages"
        assert seen, "c marked b's message as read, so b never sees 'stop the deploy'; all agents share one token"
