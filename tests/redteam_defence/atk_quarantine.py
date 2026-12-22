"""Group Q: the admin route that sets a damaged login log aside (written against b5ae90ff)."""
from __future__ import annotations

import hashlib
import time

from common import ADMIN, ATTACKER, Box, box, probe

ROUTE = "/admin/quarantine-auth-log"


def _cut(b):
    path = b.root / "auth.jsonl"
    path.write_text("\n".join(path.read_text().splitlines()[:1]) + "\n")
    return path


def _asides(b):
    return [p for p in b.root.iterdir() if p.name.startswith("auth.jsonl.quarantined-")]


@probe("Q01", "High", "The route runs without the admin key, on a healthy or a damaged log")
def q01():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        for damaged in (False, True):
            if damaged:
                _cut(b)
            for src in ("127.0.0.1", ATTACKER):
                for extra in ({}, {"X_Admin_Key": ""}, {"X_Admin_Key": "wrong-key-wrong-key-12345"}, {"X_Admin_Key": ADMIN[:-1]}):
                    status, _ = b.call("POST", ROUTE, {}, src=src, token=token, **extra)
                    assert status >= 400, f"{extra} gave {status}"
                for method in ("GET", "PUT", "DELETE"):
                    assert b.call(method, ROUTE, src=src, token=token, X_Admin_Key=ADMIN)[0] >= 400
            assert not _asides(b), "log moved without the admin key"


@probe("Q02", "High", "The route runs when the server has no admin key set")
def q02():
    with box() as b:
        b.server.admin_key = None
        for extra in ({}, {"X_Admin_Key": ""}, {"X_Admin_Key": "None"}):
            assert b.call("POST", ROUTE, {}, **extra)[0] in (401, 403)
        assert not _asides(b)


@probe("Q03", "Medium", "Pressing it twice in one second destroys the evidence kept the first time")
def q03():
    with box() as b:
        _, key = b.user()
        for _ in range(3):
            b.login("Ana", key)
        path = _cut(b)
        evidence = path.read_bytes()
        time.sleep(1.02 - time.time() % 1)  # start of a second, so both calls share it
        for _ in range(2):
            assert b.call("POST", ROUTE, {}, X_Admin_Key=ADMIN)[0] == 200
        assert any(p.read_bytes() == evidence for p in _asides(b)), "the damaged log was overwritten by the second one"


@probe("Q04", "Low", "The log set aside can be changed later without anyone knowing")
def q04():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)  # at least two lines, so the cut really damages the log
        path = _cut(b)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        out = b.call("POST", ROUTE, {}, X_Admin_Key=ADMIN)[1]
        assert digest[:16] in path.read_text() or digest[:16] in str(out), "the new log does not record a hash of the old one"


@probe("Q05", "High", "With the default setup (no admin key) a damaged login log has no way back")
def q05():
    with box() as b:
        b.server.admin_key = None  # the default: MAHIKI_ADMIN_KEY is optional
        _, key = b.user()
        b.login("Ana", key)
        _cut(b)
        b.call("POST", ROUTE, {})
        status, _ = b.call("POST", "/login", {"name": "Ana", "key": key})
        from mahiki.__main__ import build_parser
        has_cli = "quarantine" in build_parser().format_help()
        assert status == 200 or has_cli, f"correct login gives {status}, the route needs a key nobody set, and there is no command for it"
