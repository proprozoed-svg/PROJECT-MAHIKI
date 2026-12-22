"""Device allow-list (new in 62d8e60a): attacks D1-D5. Not in the advisor plan; added because the
fix commit put a new gate in front of every route."""
from __future__ import annotations

import time

from harness import InProc, Live
from rt import RTCase


class Devices(RTCase):
    def test_d1_device_key_alone_holds_a_slot(self):
        s = self.own(Live(args=["--max-devices", "3"]))
        c = s.client
        # the admin device (rtadmin) is device 1; two more users each get one device
        owner_key = c.adduser("owner")
        c.adduser("guest1"); c.adduser("guest2")
        res = {}
        # A thief holds only device keys (no user key, no token) and pings with no session at all.
        for g in ("guest1", "guest2"):
            res[f"{g} device, no token: GET /me"] = c.req("GET", "/me", device=c.dev_of_user[g])[0]
        st, p = c.req("POST", "/login", {"name": "owner", "key": owner_key}, device=c.dev_of_user["owner"])
        res["owner logs in from their own device"] = (st, str(p)[:120])
        st2, _ = c.req("GET", "/admin/users", admin=True)
        res["admin call from the admin device (still active)"] = st2
        res["admin key from a second admin device"] = c.req("GET", "/admin/users", admin=True,
                                                            device=s.new_device("rtadmin", "laptop 2"))[0]
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.ev("a slot is taken before the token is checked, and kept for 30 minutes after the last request")
        self.assertEqual(st, 200, "device keys with no valid session lock the owner out (limit 3)")

    def test_d2_revoke_from_cli_while_server_runs(self):
        s = self.own(Live(args=["--max-devices", "3"]))
        c = s.client
        key, tok = c.user("alice")
        dev2 = s.new_device("alice", "second")
        before = c.req("GET", "/me", token=tok)[0]
        did = [l.split()[0] for l in s.cli("device", "list").stdout.splitlines() if "alice" in l]
        self.ev("device list rows for alice:", did)
        ref = next(d for d in did if len(d) >= 6)
        r = s.cli("device", "revoke", ref)
        after = c.req("GET", "/me", token=tok)[0]
        # in use now: admin device, alice's revoked device (if its slot is kept), and dev2 below
        reuse = c.req("GET", "/me", token=tok, device=dev2)[0]
        k3 = c.adduser("carol")
        st3, p3 = c.req("POST", "/login", {"name": "carol", "key": k3}, device=c.dev_of_user["carol"])
        self.ev(f"CLI revoke {ref} -> rc {r.returncode} {r.stdout.strip()[:70]!r}")
        self.ev(f"/me with the session token: before {before}; from the revoked device {after};"
                f" the same token from alice's 2nd device {reuse}")
        self.ev(f"limit 3 (admin device, revoked device, alice's 2nd): carol logs in -> {st3} {str(p3)[:120]}")
        self.assertEqual(after, 401)
        self.assertEqual(reuse, 401, "a session started on a revoked device lives on: the CLI ends sessions only in its own process")
        self.assertEqual(st3, 200, "a revoked device keeps its slot on the running server for 30 minutes")

    def test_d3_device_and_token_of_different_users(self):
        s = self.own(InProc())
        c = s.client
        ka, ta = c.user("alice")
        kb, tb = c.user("bob")
        res = {
            "alice token + bob device": c.req("GET", "/me", token=ta, device=c.dev_of_user["bob"]),
            "login as alice from bob's device (right key)": c.req("POST", "/login", {"name": "alice", "key": ka},
                                                                   device=c.dev_of_user["bob"]),
            "login as alice from bob's device (wrong key)": c.req("POST", "/login", {"name": "alice", "key": "k_x"},
                                                                   device=c.dev_of_user["bob"]),
            "no device key, valid token": c.req("GET", "/me", token=ta, device=None),
            "made-up device key": c.req("GET", "/me", token=ta, device="dk_" + "A" * 43),
            "device key without prefix": c.req("GET", "/me", token=ta, device=c.dev_of_user["alice"][3:]),
        }
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        oracle = res["login as alice from bob's device (right key)"][0] != res["login as alice from bob's device (wrong key)"][0]
        self.ev("login from another account's device tells a right key (403) from a wrong one (401):", oracle)
        self.assertEqual(res["alice token + bob device"][0], 403)
        self.assertEqual(res["no device key, valid token"][0], 401)
        self.assertFalse(oracle, "a key-check oracle: a stolen device key lets you test another user's key, with a different answer")

    def test_d4_revoke_ref_wildcards(self):
        s = self.own(Live())
        s.cli("adduser", "alice")
        s.new_device("alice", "phone")
        listed = s.cli("device", "list").stdout
        r = s.cli("device", "revoke", "%%%%%%")
        r2 = s.cli("device", "revoke", "______")
        self.ev(f"CLI device revoke '%%%%%%' -> rc {r.returncode} {r.stdout.strip()[:90]!r}")
        self.ev(f"CLI device revoke '______' -> rc {r2.returncode} {r2.stdout.strip()[:90]!r}")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotEqual(r2.returncode, 0, "the id prefix is a LIKE pattern: wildcards match devices")

