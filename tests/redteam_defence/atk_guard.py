"""Group G: get round the rate limit and bans, or turn them on a real user."""
from __future__ import annotations

import ipaddress
import json
import time

from common import ADMIN, ATTACKER, box, probe
from mahiki import defence
from mahiki.defence import PROBE_LIMIT, RATE_LIMIT, Guard


@probe("G01", "Medium", "Methods with no handler (OPTIONS) skip the rate limit")
def g01():
    with box() as b:
        req = f"OPTIONS / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()
        for _ in range(RATE_LIMIT + 20):
            b.raw(req, src=ATTACKER)
        status, _ = b.call("GET", "/health", src=ATTACKER)
        assert status == 429, f"{RATE_LIMIT + 20} OPTIONS requests in under a minute, then GET /health gave {status}"


@probe("G02", "Medium", "Credential stuffing never becomes a ban or an alert")
def g02():
    with box() as b:
        seen = {}
        for i in range(200):
            status, _ = b.call("POST", "/login", {"name": f"user{i}", "key": "guess"}, src=ATTACKER)
            seen[status] = seen.get(status, 0) + 1
        assert b.server.guard.banned_for(ATTACKER) > 0, f"200 wrong logins, answers {seen}, no ban"
        assert "security_banned" in b.auth_log(), "ban not journaled"


@probe("G03", "Medium", "Admin key guessing is never banned, journaled or alerted")
def g03():
    with box() as b:
        seen = {}
        for i in range(200):
            status, _ = b.call("GET", "/admin/bans", src=ATTACKER, X_Admin_Key=f"guess-number-{i:020d}")
            seen[status] = seen.get(status, 0) + 1
        assert b.server.guard.banned_for(ATTACKER) > 0 and "security_" in b.auth_log(), \
            f"200 wrong admin keys, answers {seen}, banned={b.server.guard.banned_for(ATTACKER) > 0}, " \
            f"journal lines={len(b.auth_log().splitlines())}"


@probe("G04", "Medium", "A server restart forgets every ban")
def g04():
    from common import Box
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        b = Box(Path(tmp) / "home")
        for _ in range(PROBE_LIMIT + 2):
            b.call("GET", "/nope", src=ATTACKER)
        before = b.call("GET", "/health", src=ATTACKER)[0]
        b.close()
        b = Box(Path(tmp) / "home")
        after = b.call("GET", "/health", src=ATTACKER)[0]
        b.close()
        assert before == 429, f"setup: expected a ban, got {before}"
        assert after == 429, f"banned before restart, {after} after it"


@probe("G05", "Medium", "One IPv6 /64 gives an attacker unlimited fresh addresses")
def g05():
    guard = Guard(clock=lambda: 1000.0)
    net = ipaddress.ip_network("2001:db8:1:2::/64")
    refused = 0
    for i in range(2000):
        address = str(net[i + 1])
        if guard.admit(address) is not None:
            refused += 1
        guard.refused(address, 404)
    assert refused > 0, "2000 probes from one home-sized /64, none refused"


@probe("G06", "Medium", "Address churn wipes strike history, so repeat bans never escalate")
def g06():
    now = [1000.0]
    old, defence.MAX_TRACKED = defence.MAX_TRACKED, 100
    try:
        guard = Guard(clock=lambda: now[0], exempt=frozenset())
        for _ in range(PROBE_LIMIT + 1):
            guard.refused("203.0.113.7", 404)
        now[0] += defence.BAN_STEPS_S[0] + 1
        for i in range(300):
            guard.admit(f"198.51.{i // 250}.{i % 250}")
        for _ in range(PROBE_LIMIT + 1):
            guard.refused("203.0.113.7", 404)
        got = guard.banned_for("203.0.113.7")
        assert got > defence.BAN_STEPS_S[0], f"second offence got the first-offence ban ({got:.0f}s)"
    finally:
        defence.MAX_TRACKED = old


@probe("G07", "Medium", "An active ban can be evicted by filling the table")
def g07():
    old, defence.MAX_TRACKED = defence.MAX_TRACKED, 100
    try:
        guard = Guard(clock=lambda: 1000.0, exempt=frozenset())
        for _ in range(PROBE_LIMIT + 1):
            guard.refused("203.0.113.7", 404)
        for i in range(1000):
            guard.admit(f"198.51.{i // 250}.{i % 250}")
        assert guard.banned_for("203.0.113.7") > 0, "ban evicted"
    finally:
        defence.MAX_TRACKED = old


@probe("G08", "Medium", "A full table makes every request slow for everyone (global lock)")
def g08():
    guard = Guard(exempt=frozenset())
    for i in range(defence.MAX_TRACKED):
        guard.admit(f"n{i}")
    start = time.perf_counter()
    for i in range(500):
        guard.admit(f"m{i}")
    each = (time.perf_counter() - start) / 500 * 1000
    assert each < 0.5, f"each new address costs {each:.2f} ms under the global lock once {defence.MAX_TRACKED} are tracked"


@probe("G09", "Medium", "Someone on the same address gets a signed-in family member blocked")
def g09():
    with box() as b:
        _, key = b.user("Ana")
        token = b.login("Ana", key, src=ATTACKER)
        for _ in range(PROBE_LIMIT + 2):
            b.call("GET", "/nope", src=ATTACKER)
        assert b.call("GET", "/health", src=ATTACKER)[0] == 429, "setup: no ban"
        status, _ = b.call("GET", "/me", src=ATTACKER, token=token)
        assert status == 200, f"valid session behind the same router got {status}"


@probe("G10", "Medium", "Behind a reverse proxy the whole defence is off")
def g10():
    try:
        with box(trusted_proxies=("127.0.0.1",)) as b:
            for _ in range(PROBE_LIMIT + 5):
                b.call("GET", "/nope", X_Forwarded_For="203.0.113.7")
            assert b.call("GET", "/health", X_Forwarded_For="203.0.113.7")[0] == 429, "attacker behind the proxy not banned"
            assert b.call("GET", "/health", X_Forwarded_For="203.0.113.8")[0] == 200, "another visitor was banned too"
            # The attacker adds a forged hop on the left. The proxy's own entry on the right must win.
            assert b.call("GET", "/health", X_Forwarded_For="203.0.113.8, 203.0.113.7")[0] == 429, "forged hop dodged the ban"
    except TypeError:
        raise AssertionError("no trusted-proxy setting, and loopback is exempt: every visitor through a "
                             "local proxy skips the limits") from None


@probe("G11", "High", "A spoofed X-Forwarded-For gets a real user banned, or dodges a ban")
def g11():
    with box() as b:
        for i in range(PROBE_LIMIT + 5):
            b.call("GET", "/nope", src=ATTACKER, X_Forwarded_For="203.0.113.9", Forwarded="for=203.0.113.9")
        assert b.server.guard.banned_for("203.0.113.9") == 0, "victim banned"
        assert b.server.guard.banned_for(ATTACKER) > 0, "attacker dodged the ban"


@probe("G12", "Medium", "The real server never tells the owner about an attack")
def g12():
    import inspect
    import mahiki.__main__ as cli
    assert "on_alert" in inspect.getsource(cli), "serve never sets Service.on_alert, so a ban only reaches a log file"


@probe("G13", "High", "Admin ban routes answer without the admin key")
def g13():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        for t in (None, token):
            assert b.call("GET", "/admin/bans", token=t)[0] in (401, 403)
            assert b.call("POST", "/admin/unban", {"address": ATTACKER}, token=t)[0] in (401, 403)
        assert b.call("GET", "/admin/bans", X_Admin_Key=ADMIN)[0] == 200


@probe("G14", "Medium", "Hostile text in unban or a ban reaches the journal raw")
def g14():
    with box() as b:
        for bad in ("x\n{\"seq\":1}", "\u202e1.1.1.1", "a" * 65, "", 5, None, ["1.1.1.1"]):
            assert b.call("POST", "/admin/unban", {"address": bad}, X_Admin_Key=ADMIN)[0] in (200, 400)
        for line in b.auth_log().splitlines():
            json.loads(line)
