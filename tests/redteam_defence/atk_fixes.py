"""Group F: attacks on the round 1 and 2 fixes themselves (written against 61e6bc07)."""
from __future__ import annotations

import ipaddress
import os
import tempfile
import time
from pathlib import Path

from common import ADMIN, ATTACKER, box, probe
from mahiki import defence, entry_gate
from mahiki.defence import PROBE_LIMIT, RATE_LIMIT, Guard

PHRASE = "correct-Horse-battery-7-staple"
HOST = b"Host: 127.0.0.1\r\n"


def _flood(b, request: bytes) -> int:
    for _ in range(RATE_LIMIT + 20):
        b.raw(request, src=ATTACKER)
    return b.call("GET", "/health", src=ATTACKER)[0]


@probe("F01", "Medium", "Made-up or uncommon methods (TRACE, FOO) still skip the rate limit")
def f01():
    with box() as b:
        status = _flood(b, b"FOO / HTTP/1.1\r\n" + HOST + b"Connection: close\r\n\r\n")
        assert status == 429, f"{RATE_LIMIT + 20} FOO requests, then GET /health gave {status}"


@probe("F02", "Medium", "Requests refused for bad framing skip the rate limit")
def f02():
    with box() as b:
        status = _flood(b, b"POST /api/v1/login HTTP/1.1\r\n" + HOST + b"Transfer-Encoding: chunked\r\n\r\n")
        assert status == 429, f"{RATE_LIMIT + 20} chunked requests, then GET /health gave {status}"


@probe("F03", "Medium", "The passphrase lock does not stop guessing: the right guess still works while locked")
def f03():
    with box(entry_passphrase=PHRASE) as b:
        for i in range(60):
            wrong = b.call("GET", "/me", X_Entry_Passphrase=f"g{i}")
        right = b.call("GET", "/me", X_Entry_Passphrase=PHRASE)
        assert wrong[0] == 429, f"setup: not locked, {wrong}"
        assert right == wrong, f"locked: wrong guess {wrong[0]}, right guess {right[0]} {right[1]}, so guesses can go on at full speed"


@probe("F04", "Medium", "The passphrase lock counts IPv6 addresses one by one")
def f04():
    lim = entry_gate.EntryLimiter(clock=lambda: 1000.0)
    key = getattr(lim, "key_for", Guard.key_for)
    net = ipaddress.ip_network("2001:db8:1:2::/64")
    for i in range(100):
        lim.failed(str(net[i + 1]))
    assert key and lim.locked(str(net[500])), "100 wrong guesses from one /64, next address in it is not locked"


@probe("F05", "Medium", "After 10,000 addresses the passphrase lock stops working for good")
def f05():
    now = [1000.0]
    lim = entry_gate.EntryLimiter(clock=lambda: now[0])
    for i in range(10_000):
        now[0] += 1.0  # old entries are long outside the 10 minute window
        lim.failed(str(ipaddress.IPv4Address(0x0B000000 + i)))
    for _ in range(100):
        lim.failed("203.0.113.7")
    assert lim.locked("203.0.113.7"), "100 wrong guesses from a new address, never locked: old entries are not cleared"


@probe("F06", "Medium", "64 banned addresses are enough to push out a ban")
def f06():
    old, defence.MAX_TRACKED = defence.MAX_TRACKED, 500
    try:
        guard = Guard(clock=lambda: 1000.0, exempt=frozenset())
        for i in range(70):
            for _ in range(PROBE_LIMIT + 1):
                guard.refused(f"203.0.113.{i}", 404)
        for i in range(600):
            guard.admit(f"198.51.{i // 250}.{i % 250}")
        lost = sum(guard.banned_for(f"203.0.113.{i}") == 0 for i in range(70))
        assert lost == 0, f"{lost} of 70 active bans gone, while hundreds of idle records were kept"
    finally:
        defence.MAX_TRACKED = old


@probe("F07", "Medium", "Admin key guessing through a local proxy or the server itself leaves no record")
def f07():
    with box() as b:
        b.user()
        device = b.device()  # without one the server refuses before it looks at the key
        for i in range(100):
            b.call("GET", "/admin/bans", X_Admin_Key=f"guess-number-{i:020d}", **device)
        assert b.auth_log().strip(), "100 wrong admin keys from loopback, no journal line and no alert"


@probe("F08", "Medium", "net.fetch still returns page text with direction-changing or control characters")
def f08():
    from mahiki.egress import EgressPolicy, edit_hosts
    with tempfile.TemporaryDirectory() as tmp:
        edit_hosts(tmp, add="a.example.com")
        pol = EgressPolicy(tmp, resolver=lambda h: ["93.184.216.34"],
                           transport=lambda *a: (200, None, "Pay \u202egro.live \x1b[31m\u200b".encode()))
        body = pol.fetch({"url": "https://a.example.com/"}, lambda r: None)["body"]
        assert not any(c in body for c in "\u202e\x1b\u200b"), ascii(body)


@probe("F09", "Low", "Cleaning page text breaks Hindi (joiners removed)")
def f09():
    from mahiki.egress import clean_text
    word = "\u0915\u094d\u200d\u0937"  # ka, virama, zero width joiner, ssa: a deliberate Hindi spelling
    assert clean_text(word) == word, "the joiner inside a Hindi word was removed"


@probe("F10", "High", "The fixes lock out a real user: normal use while someone else attacks")
def f10():
    with box(entry_passphrase=PHRASE) as b:
        _, key = b.user()
        for i in range(60):
            b.call("POST", "/login", {"name": "Ana", "key": "bad"}, src=ATTACKER, X_Entry_Passphrase=f"g{i}")
        status, body = b.call("POST", "/login", {"name": "Ana", "key": key}, src="127.0.0.3", X_Entry_Passphrase=PHRASE)
        assert status == 200, f"login from another address gave {status}"
        head = {"token": body["token"], "X_Entry_Passphrase": PHRASE, "src": "127.0.0.3"}
        assert b.call("POST", "/chat", {"message": "tell me a story"}, **head)[0] == 200
        assert b.call("GET", "/admin/bans", src=ATTACKER, X_Admin_Key=ADMIN)[0] == 200, "owner's admin key refused"
