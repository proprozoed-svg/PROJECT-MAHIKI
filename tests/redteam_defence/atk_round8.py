"""Group U: attacks on the round 7 fixes (written against c15b2a9f)."""
from __future__ import annotations

import socket
import time
from pathlib import Path

from common import ADMIN, box, probe


@probe("U01", "Medium", "Connections that send headers but never the body fill the cap and cannot be evicted")
def u01():
    with box() as b:
        socks = []
        try:
            for i in range(240):
                s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(f"127.0.4.{i % 12 + 1}", 0))
                s.sendall(b"POST /api/v1/login HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Requested-With: mahiki\r\nContent-Length: 50\r\n\r\n")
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
        assert set(got.values()) == {200}, f"240 requests waiting for a body, from 12 addresses: {got}"


@probe("U02", "Medium", "With a damaged login log, a right and a wrong key get different answers")
def u02():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)
        path = b.root / "auth.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")
        right = b.call("POST", "/login", {"name": "Ana", "key": key})
        wrong = b.call("POST", "/login", {"name": "Ana", "key": "nope"})
        assert right == wrong and right[0] == 503, f"right {right}, wrong {wrong}"


@probe("U03", "High", "With a damaged login log the kill switch does not work")
def u03():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        path = b.root / "auth.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")
        b.call("PUT", "/kill-switch", {"engaged": True}, token=token, X_Admin_Key=ADMIN)
        assert b.svc.kill_status()["engaged"], "the owner pressed stop and it did not engage"


@probe("U04", "High", "Recovery moves or changes logs that are fine, or another user's log")
def u04():
    with box() as b:
        for name in ("Ana", "Ben"):
            uid, key = b.user(name)
            token = b.login(name, key)
            for _ in range(2):  # two journal lines, so the cut below really damages the log
                b.call("POST", "/chat", {"message": "write a python function"}, token=token)
            if name == "Ana":
                ana = b.root / "users" / uid
            else:
                ben = b.root / "users" / uid
        before = {p.name: p.read_bytes() for p in ben.glob("*.jsonl")}
        path = ana / "journal.jsonl"
        assert len(path.read_text().splitlines()) >= 2, "setup: nothing to cut"
        path.write_text(path.read_text().splitlines()[0] + "\n")
        assert b.call("POST", "/admin/quarantine-auth-log", {}, X_Admin_Key=ADMIN)[0] == 200
        moved = [str(Path(p).relative_to(b.root)) for p in b.root.rglob("*.quarantined-*")]
        assert moved and all(m.startswith(f"users/{ana.name}/journal.jsonl") for m in moved), moved
        assert before == {p.name: p.read_bytes() for p in ben.glob("*.jsonl")}, "Ben's logs changed"
