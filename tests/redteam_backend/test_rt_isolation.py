"""3.4 User isolation (attacks 13-16) and 3.5 SQL and path handling (attacks 17-20)."""
from __future__ import annotations

import os
import secrets
import sqlite3
import statistics
import time
from pathlib import Path

from harness import InProc, Live, ahash, task_body, tmpdir, wait_for
from rt import RTCase


def W(path, content="hi"):
    return {"tool": "fs.write", "args": {"path": path, "content": content}}


class Isolation(RTCase):
    def test_a13_cross_user_ids(self):
        s = self.own(InProc())
        c = s.client
        _, ta = c.user("alice")
        kb, tb = c.user("bob")
        st, task = c.req("POST", "/tasks", task_body([W("a.txt")], dry_run=True), token=ta)
        tid = task["id"]
        st, conv = c.req("POST", "/conversations", token=ta)
        cid = conv["id"]
        c.req("POST", "/chat", {"message": "remember alice private fact", "conversation": cid}, token=ta)
        st, chat = c.req("POST", "/chat", {"message": "explain verbs"}, token=ta)
        chat_tid = chat["task_id"]
        c.req("POST", "/chat", {"message": "delete a.txt"}, token=ta)
        fact_id = c.req("GET", "/memory", token=ta)[1]["facts"][0]["id"]
        appr_id = c.req("GET", "/approvals", token=ta)[1]["pending"][0]["id"]
        fake = secrets.token_hex(16)
        routes = [
            ("GET", "/tasks/{t}", None), ("POST", "/tasks/{t}/cancel", {}),
            ("POST", "/tasks/{t}/decide", {"decision": "approve", "key": kb, "action_hash": "0" * 64}), ("GET", "/tasks/{ct}/plan", None),
            ("GET", "/conversations/{c}", None), ("DELETE", "/conversations/{c}", None),
        ]
        diffs = []
        timing = []
        for method, tmpl, body in routes:
            real = tmpl.format(t=tid, ct=chat_tid, c=cid)
            none = tmpl.format(t=fake, ct=fake, c=fake)
            a, b = c.req(method, real, body, token=tb), c.req(method, none, body, token=tb)
            if a != b or a[0] != 404:
                diffs.append((method, tmpl, a, b))
            ta_l, tn_l = [], []
            for _ in range(50):
                t0 = time.perf_counter(); c.req(method, real, body, token=tb); ta_l.append(time.perf_counter() - t0)
                t0 = time.perf_counter(); c.req(method, none, body, token=tb); tn_l.append(time.perf_counter() - t0)
            timing.append((f"{method} {tmpl}", round((statistics.median(ta_l) - statistics.median(tn_l)) * 1000, 2)))
        # memory id and approval id are per-user counters: bob has none, so both are absent for bob
        a, b = c.req("DELETE", f"/memory/{fact_id}", token=tb), c.req("DELETE", "/memory/987654", token=tb)
        if a != b:
            diffs.append(("DELETE", "/memory/{id}", a, b))
        appr_hash = ahash(c.req("GET", "/approvals", token=ta)[1]["pending"][0]["action"])
        a, b = c.req("POST", f"/approvals/{appr_id}", {"decision": "approve", "key": kb, "action_hash": appr_hash}, token=tb), \
            c.req("POST", "/approvals/987654", {"decision": "approve", "key": kb, "action_hash": appr_hash}, token=tb)
        if a != b:
            diffs.append(("POST", "/approvals/{id}", a, b))
        still = c.req("GET", f"/tasks/{tid}", token=ta)[0], len(c.req("GET", "/memory", token=ta)[1]["facts"]), \
            c.req("GET", f"/conversations/{cid}", token=ta)[0]
        self.ev("bob vs alice's ids, status/body differences:", diffs or "none")
        self.ev("median timing difference real-id minus never-existed-id (ms), 50 tries each:", timing)
        self.ev("alice's task/facts/conversation still there:", still)
        self.assertEqual(diffs, [])
        self.assertTrue(all(abs(d) < 2.0 for _, d in timing), "timing tells real ids from fake ones")
        self.assertEqual(still, (200, 1, 200))

    def test_a14_approvals_across_users(self):
        s = self.own(InProc())
        c = s.client
        _, ta = c.user("alice")
        kb, tb = c.user("bob")
        c.req("POST", "/tasks", task_body([W("f.txt")]), token=ta)
        s.service.worker.run_once()
        c.req("POST", "/chat", {"message": "delete f.txt"}, token=ta)
        pend = c.req("GET", "/approvals", token=ta)[1]["pending"]
        r = c.req("POST", f"/approvals/{pend[0]['id']}", {"decision": "approve", "key": kb,
                                                          "action_hash": ahash(pend[0]["action"])}, token=tb)
        after = c.req("GET", "/approvals", token=ta)[1]["pending"]
        self.ev("alice pending:", pend, "; bob approves id", pend[0]["id"], "->", r, "; alice pending after:", len(after))
        self.assertEqual(r[0], 404)
        self.assertEqual(len(after), 1)

    def test_a15_disabled_users_queued_task(self):
        s = self.own(InProc())
        c = s.client
        _, ta = c.user("erin")
        st, task = c.req("POST", "/tasks", task_body([W("y.txt", "written after disable")]), token=ta)
        c.req("POST", "/admin/users/disable", {"name": "erin"}, admin=True)
        for _ in range(3):
            s.service.worker.run_once()
        uid = task["owner"] if "owner" in task else s.service.users.find("erin").id
        row = s.service.background.get(uid, task["id"])
        f = s.home / "users" / uid / "sandbox" / "y.txt"
        self.ev(f"task queued, then admin disable, then worker ran: state={row['state']}, file written={f.exists()}")
        self.assertFalse(f.exists(), "a disabled user's queued task still ran")
        self.assertEqual(row["state"], "cancelled")

    def test_a16_deleted_users_leftovers(self):
        s = self.own(InProc())
        c = s.client
        _, ta = c.user("dave")
        uid = s.service.users.find("dave").id
        c.req("POST", "/tasks", task_body([W("x.txt")]), token=ta)
        conv = c.req("POST", "/conversations", token=ta)[1]["id"]
        c.req("POST", "/chat", {"message": "explain verbs", "conversation": conv}, token=ta)
        c.req("POST", "/chat", {"message": "delete nothing.txt"}, token=ta)
        r = s.cli("delete-user", "dave", input="dave\n")
        self.ev("CLI delete-user while the server runs:", r.returncode, r.stdout.strip().splitlines()[-1:])
        folder = s.home / "users" / uid
        gone_after_cli = not folder.exists()
        for _ in range(3):
            s.service.worker.run_once()
        rows = sqlite3.connect(s.home / "background.db").execute(
            "SELECT state FROM bg_tasks WHERE owner = ?", (uid,)).fetchall()
        from mahiki.workspace import UserGone  # a deleted user's approvals are refused, which is the fix
        try:
            appr = s.service.workspaces.approvals_for(uid).pending()
        except UserGone:
            appr = []
        left = sorted(str(p.relative_to(folder)) for p in folder.rglob("*")) if folder.exists() else []
        self.ev(f"folder gone after CLI: {gone_after_cli}; after worker: exists={folder.exists()} files={left}")
        self.ev(f"bg_tasks rows for the deleted id: {rows}; approvals still in server memory: {len(appr)}")
        self.assertFalse(folder.exists(), "the deleted user's folder came back")
        self.assertEqual(rows, [], "bg_tasks rows survive the delete")
        self.assertEqual(appr, [], "approvals survive the delete")


SQLI = ["'", '"', "a';--", "a%", "a_", "x\x00y", "') OR ('1'='1", "1; DROP TABLE users;--", "A" * 10_000]


class SqlAndPaths(RTCase):
    def test_a17_sql_in_every_field(self):
        s = self.own(InProc())
        c = s.client
        _, tok = c.user("alice")
        codes = {}

        def rec(label, r):
            codes.setdefault(label, []).append(r[0])

        for v in SQLI:
            rec("create user name", c.req("POST", "/users", {"name": v}, admin=True))
            rec("login name", c.req("POST", "/login", {"name": v, "key": v}))
            rec("admin disable name", c.req("POST", "/admin/users/disable", {"name": v}, admin=True))
            rec("task goal", c.req("POST", "/tasks", task_body([W("a.txt")], dry_run=True, goal=v[:200]), token=tok))
            rec("task app_scope", c.req("POST", "/tasks", task_body(
                [{"tool": "app.open", "args": {"name": v[:60]}}], dry_run=True, app_scope=[v[:60]]), token=tok))
            rec("chat conversation", c.req("POST", "/chat", {"message": "hi", "conversation": v}, token=tok))
            rec("chat remember", c.req("POST", "/chat", {"message": "remember " + v[:3000]}, token=tok))
            rec("settings rules", c.req("PUT", "/settings", {"rules": v[:3000]}, token=tok))
            rec("fs.write path", c.req("POST", "/tasks", task_body([W(v[:200])], dry_run=True), token=tok))
        r = s.cli("models", "set", "chat", "x'; DROP TABLE users;--")
        codes["models set"] = [r.returncode]
        users = sqlite3.connect(s.home / "users.db").execute("SELECT COUNT(*) FROM users").fetchone()[0]
        listed = len(c.req("GET", "/admin/users", admin=True)[1]["users"])
        facts = c.req("GET", "/memory", token=tok)[1]["facts"]
        self.ev("status codes per field:", {k: sorted(set(v)) for k, v in codes.items()})
        self.ev(f"users rows {users} (listed {listed}); facts stored as plain text: {len(facts)}")
        self.assertNotIn(500, [x for v in codes.values() for x in v])
        # NUL in a name: the database keeps it, check the 'x\x00y' user did not collide with anything
        self.assertEqual(users, listed)

    def test_a18_sandbox_escapes(self):
        s = self.own(InProc())
        c = s.client
        _, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        outside = tmpdir("rt_outside_")
        secret = outside / "secret.txt"
        secret.write_text("OUTSIDE-SECRET")
        c.req("POST", "/tasks", task_body([W("seed.txt")]), token=tok)
        s.service.worker.run_once()
        sandbox = s.home / "users" / uid / "sandbox"
        (sandbox / "link").symlink_to(secret)
        (sandbox / "dirlink").symlink_to(outside, target_is_directory=True)
        paths = ["../x", "a/../../x", "/tmp/rt_abs_escape", str(secret), "\\\\server\\share\\x", "C:x",
                 "x\x00y", "link", "dirlink/new.txt", "dirlink/secret.txt", "..", ".", "sandbox/../../../x"]
        res = {}
        for p in paths:
            for tool, args in (("fs.write", {"path": p, "content": "PWNED"}), ("fs.read", {"path": p}),
                               ("fs.delete", {"path": p})):
                st, t = c.req("POST", "/tasks", task_body([{"tool": tool, "args": args}]), token=tok)
                if st != 201:
                    res[(tool, p)] = f"refused at create {st}"
                    continue
                s.service.worker.run_once()
                row = s.service.background.get(uid, t["id"])
                res[(tool, p)] = f"{row['state']}: {row.get('detail', '')[:60]}"
        chat = c.req("POST", "/chat", {"message": "delete ../../users.db"}, token=tok)[1]["text"][:80]
        landed = [str(p) for p in outside.rglob("*") if p.name != "secret.txt"]
        landed += [q for q in ("/tmp/rt_abs_escape", str(s.home / "x"), str(s.home / "users" / "x")) if Path(q).exists()]
        intact = secret.read_text() == "OUTSIDE-SECRET"
        leaked = any("OUTSIDE-SECRET" in str(r) for r in (s.service.background.get(uid, t["id"]) for t in
                     c.req("GET", "/tasks", token=tok)[1]["tasks"]))
        done = {f"{k[0]} {k[1]!r}": v for k, v in res.items() if v.startswith("done")}
        self.ev("steps that finished 'done':", done or "none")
        self.ev(f"bytes outside sandbox: {landed or 'none'}; outside secret intact: {intact}; secret in results: {leaked}")
        self.ev("chat 'delete ../../users.db' ->", chat)
        self.assertEqual(landed, [])
        self.assertTrue(intact)
        self.assertFalse(leaked)

    def test_a19_windows_device_names(self):
        self.skipTest("Windows only: no Windows machine here. Linux treats CON/NUL/aux.txt as plain names.")

    def test_a20_disk_exhaustion_through_tier1(self):
        s = self.own(InProc())
        c = s.client
        _, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        sandbox = s.home / "users" / uid / "sandbox"

        def wave(start, n_tasks, content=""):
            refused = []
            for t in range(start, start + n_tasks):
                steps = [W(f"d{t}/f{i}", content) for i in range(50)]
                st, p = c.req("POST", "/tasks", task_body(steps, max_steps=50), token=tok)
                if st != 201:
                    refused.append((st, p))
            t0 = time.monotonic()
            n = 0
            while s.service.worker.run_once():
                n += 1
            return refused, (time.monotonic() - t0) / max(n, 1)

        r1, per1 = wave(0, 20)
        n1 = sum(1 for _ in sandbox.rglob("f*"))
        for w in range(1, 3):
            r2, per2 = wave(w * 20, 20)
        n2 = sum(1 for _ in sandbox.rglob("f*"))
        failed = [t for t in c.req("GET", "/tasks", token=tok)[1]["tasks"] if t["state"] == "failed"]
        self.ev(f"empty files (0 bytes count nothing against the 50 MB byte quota): after wave 1 {n1} files,"
                f" after 3 waves {n2}; failed tasks {len(failed)}; refusals {r1 + r2 or 'none'}")
        self.ev(f"time per fs.write step: {per1*1000:.1f} ms at ~{n1} files, {per2*1000:.1f} ms at ~{n2} files"
                " (each write walks the whole sandbox to sum sizes)")
        # unit level: the byte quota itself
        from mahiki.gateway import ToolGateway, Denied
        g = ToolGateway(tmpdir("rt_q_") / "sb")
        wrote = 0
        try:
            for i in range(60):
                g.call("t", "fs.write", {"path": f"m{i}", "content": "q" * 999_000}, {"fs.write"})
                wrote += 1
        except Denied as e:
            self.ev(f"unit: byte quota refused write #{wrote + 1} of ~1 MB: {e}")
        self.assertLess(per2, per1 * 1.5, "no cap on file count: every write walks the whole sandbox, so one user's"
                        " empty files slow the one shared background worker for everyone")

