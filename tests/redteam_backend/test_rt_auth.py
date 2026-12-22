"""3.1 Auth and sessions, 3.2 Lockouts and rate limits (attacks 1-8)."""
from __future__ import annotations

import concurrent.futures as cf
import os
import secrets
import time

from harness import InProc, Live, lines
from rt import RTCase


class Auth(RTCase):
    def test_a01_old_token_after_disable_enable(self):
        s = self.own(InProc())
        c = s.client
        key, tok = c.user("alice")
        self.ev("POST /admin/users/disable", c.req("POST", "/admin/users/disable", {"name": "alice"}, admin=True))
        self.ev("POST /admin/users/enable", c.req("POST", "/admin/users/enable", {"name": "alice"}, admin=True))
        st, p = c.req("GET", "/me", token=tok)
        self.ev("GET /me with the pre-disable token ->", st, p)
        self.assertEqual(st, 401)

    def test_a02_session_ends_after_cli_reset_and_disable(self):
        s = self.own(Live())
        c = s.client
        key, tok = c.user("alice")
        r = s.cli("reset-key", "alice")
        self.ev("CLI reset-key rc", r.returncode, r.stdout.splitlines()[0] if r.stdout else r.stderr[-200:])
        st, _ = c.req("GET", "/me", token=tok)
        self.ev("old token after CLI reset-key ->", st)
        self.assertEqual(st, 401)
        newkey = r.stdout.strip().splitlines()[-1]
        tok2 = c.login("alice", newkey)
        r = s.cli("disable", "alice")
        st2, _ = c.req("GET", "/me", token=tok2)
        self.ev("CLI disable rc", r.returncode, "; token after ->", st2)
        self.assertEqual(st2, 401)

    def test_a03_token_eviction_by_another_user(self):
        s = self.own(InProc())
        c = s.client
        ka, toka = c.user("alice")
        kb = c.adduser("bob")
        # 10,001 logins for bob. Done through the Service (the same code the HTTP route calls) to keep
        # the run short; 200 of them go over HTTP to show the route behaves the same.
        for _ in range(200):
            c.login("bob", kb)
        for _ in range(10_001 - 200):
            s.service.login("bob", kb, "127.0.0.1")
        st, _ = c.req("GET", "/me", token=toka)
        self.ev("bob logged in 10,001 times; alice GET /me ->", st, "; live tokens:", len(s.service.users._tokens))
        self.assertEqual(st, 200, "another user's logins pushed alice's session out")

    def test_a04_lookalike_names(self):
        s = self.own(InProc())
        c = s.client
        key = c.adduser("Alice")
        results = {}
        for name in ["alice", "ALICE", "Alice  ", " Alice", "\uff21lice", "\u0410lice", "Alice\u200b", "Al\u0456ce"]:
            st, p = c.req("POST", "/users", {"name": name}, admin=True)
            results[repr(name)] = st
        self.ev("create next to 'Alice':", results)
        st, _ = c.req("POST", "/users", {"name": "\u00c1lice"}, admin=True)  # NFC A-acute
        st2, _ = c.req("POST", "/users", {"name": "A\u0301lice"}, admin=True)  # NFD of the same
        self.ev("create 'Álice' (NFC) ->", st, "; then NFD 'A\\u0301lice' ->", st2)
        logins = {}
        for name in ["alice", "ALICE", "\uff21lice", "\u0410lice"]:
            logins[repr(name)] = c.req("POST", "/login", {"name": name, "key": key}, device=c.dev_of_user["Alice"])[0]
        self.ev("login with Alice's key as:", logins)
        created_lookalikes = [n for n, st in results.items() if st == 201]
        self.assertEqual(st2, 409, "NFD twin of an NFC name was created")
        self.assertEqual(created_lookalikes, [], "look-alike names were created next to Alice")


class Lockout(RTCase):
    def test_a05_guessing_during_a_lock(self):
        s = self.own(Live())
        c = s.client
        key = c.adduser("alice")
        for _ in range(5):
            c.req("POST", "/login", {"name": "alice", "key": "wrong"}, device=c.dev_of_user["alice"])
        # One name, one source address, a lock in place. Count how many guesses the server checks,
        # with 1 connection and with 32 parallel connections (the 0.25 s delay is per connection).
        res = {}
        for par in (1, 32):
            counts, n = {}, 0
            t0 = time.monotonic()

            def go(_):
                out = []
                while time.monotonic() - t0 < 8:
                    try:
                        out.append(c.req("POST", "/login", {"name": "alice", "key": "k_" + secrets.token_urlsafe(24)},
                                         device=c.dev_of_user["alice"])[0])
                    except OSError as e:
                        out.append(type(e).__name__)
                return out

            with cf.ThreadPoolExecutor(par) as ex:
                for out in ex.map(go, range(par)):
                    for st in out:
                        counts[st] = counts.get(st, 0) + 1
                        n += 1
            res[par] = (n, n / (time.monotonic() - t0), counts)
        st_ok, _ = c.req("POST", "/login", {"name": "alice", "key": key}, device=c.dev_of_user["alice"])
        for par, (n, rate, counts) in res.items():
            self.ev(f"locked name, 8 s of guesses on {par} connection(s): {n} guesses, {rate:.0f}/s, answers {counts}")
        self.ev("right key during the lock ->", st_ok, "(the key is checked before the lock, so every guess is still tested)")
        self.assertEqual(st_ok, 200)
        self.assertLess(res[32][1], 10.0, "guesses during a lock are still checked; the delay is per connection")

    def test_a06_admin_key_guessing_with_rotating_xff(self):
        s = self.own(Live(args=["--trusted-proxy", "127.0.0.1"]))
        c = s.client
        checked = 0
        for i in range(300):
            ip = f"2001:db8:{i // 65536:x}:{i % 65536:x}::1"
            st, _ = c.req("GET", "/admin/users", admin="wrong-key-" + str(i), headers={"X-Forwarded-For": ip})
            if st == 403:
                checked += 1
        self.ev(f"300 wrong admin keys, new IPv6 in X-Forwarded-For each try (proxy 127.0.0.1 trusted): {checked} got 403 (checked), {300 - checked} got 429")
        self.assertLessEqual(checked, 100, "no global cap: every new address gets 5 fresh admin guesses")

    def test_a07_lock_table_flood(self):
        s = self.own(InProc())
        c = s.client
        key = c.adduser("owner")
        t0 = time.monotonic()
        for i in range(10_000):
            src = f"10.{i // 65536}.{(i // 256) % 256}.{i % 256}"
            for _ in range(5):
                try:
                    s.service.login(f"n{i}", "wrong", src)
                except Exception:
                    pass
        self.ev(f"filled the name table with 10,000 locked names in {time.monotonic() - t0:.1f}s;"
                f" table size {len(s.service.users._fails)}")
        t1 = time.monotonic()
        st_ok, _ = c.req("POST", "/login", {"name": "owner", "key": key}, device=c.dev_of_user["owner"])
        d_ok = time.monotonic() - t1
        t1 = time.monotonic()
        st_bad, p_bad = c.req("POST", "/login", {"name": "freshname", "key": "wrong"}, device=c.dev_of_user["owner"])
        d_bad = time.monotonic() - t1
        t1 = time.monotonic()
        st_h, _ = c.req("GET", "/health")
        d_h = time.monotonic() - t1
        self.ev(f"right key -> {st_ok} in {d_ok*1000:.0f} ms; new name wrong key -> {st_bad} {p_bad} in {d_bad*1000:.0f} ms; health {st_h} in {d_h*1000:.0f} ms")
        self.assertEqual(st_ok, 200)
        self.assertLess(max(d_ok, d_bad, d_h), 1.0)

    def test_a08_journal_flood_from_login(self):
        s = self.own(Live())
        c = s.client
        c.adduser("alice")
        auth = s.home / "auth.jsonl"
        before = lines(auth)
        size0 = auth.stat().st_size
        n = int(os.environ.get("RT_A08_TRIES", "3000"))  # scaled down from 100,000: growth per minute is measured
        started = time.monotonic()

        def one(_):
            return c.req("POST", "/login", {"name": "alice", "key": "wrong"}, device=c.dev_of_user["alice"])[0]

        with cf.ThreadPoolExecutor(32) as ex:
            sts = list(ex.map(one, range(n)))
        after = lines(auth)
        size = auth.stat().st_size
        self.ev(f"{n} bad logins from one address: auth.jsonl {before} -> {after} lines (+{after - before}),"
                f" {size} bytes; answers 401={sts.count(401)} 429={sts.count(429)}")
        self.ev(f"growth is capped per minute (30 lines + one summary), not per request: {size - size0} bytes for {n} tries")
        windows = (time.monotonic() - started) // 60 + 2  # the run can touch one more minute at each end
        self.assertLessEqual(after - before, 31 * windows, "auth.jsonl grows past its cap per minute")
