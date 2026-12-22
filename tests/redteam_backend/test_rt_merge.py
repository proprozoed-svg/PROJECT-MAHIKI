"""3.11 Merge points of PR #13 + PR #14 (M1-M8)."""
from __future__ import annotations

import concurrent.futures as cf
import http.client
import io
import re
import sqlite3
import subprocess
import tarfile
import time
from pathlib import Path

from harness import HDR, PY, REPO, InProc, Live, ahash, clean_env, task_body, tmpdir, wait_for
from rt import RTCase


def W(path):
    return {"tool": "fs.write", "args": {"path": path, "content": "x"}}


def extract_ref(ref: str) -> Path | None:
    """Unpack mahiki/ from an older branch into a temp folder. None when the ref is not fetched."""
    r = subprocess.run(["git", "-C", str(REPO), "archive", ref, "mahiki"], capture_output=True)
    if r.returncode:
        return None
    d = tmpdir("rt_old_")
    tarfile.open(fileobj=io.BytesIO(r.stdout)).extractall(d, filter="data")
    return d


class Merge(RTCase):
    def test_m1_users_lock_and_parallel_delete(self):
        s = self.own(InProc())
        c = s.client
        res = {}
        for label, finish in (("5 parallel deletes", False), ("5 parallel --finish", True)):
            name = "victim" + ("f" if finish else "")
            _, tok = c.user(name)
            c.req("POST", "/chat", {"message": "explain verbs"}, token=tok)
            uid = s.service.users.find(name).id
            if finish:
                s.service.users.mark_deleting(uid)  # a delete that stopped part way
            with cf.ThreadPoolExecutor(5) as ex:
                codes = list(ex.map(lambda _: c.req("POST", "/admin/users/delete",
                                                    {"name": name, "confirm": name, "finish": finish}, admin=True)[0], range(5)))
            res[label] = (sorted(codes), "folder left:", (s.home / "users" / uid).exists(),
                          "row left:", s.service.users.get(uid) is not None)
        tail = (s.home / "auth.jsonl").read_text().splitlines()[-6:]
        incompletes = sum('"user_delete_incomplete"' in l for l in tail)
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.ev(f"auth.jsonl records user_delete_incomplete {incompletes} time(s) for deletes that did finish")
        src = (REPO / "mahiki" / "__main__.py").read_text()
        self.ev("CLI delete-user reads the user with service.users.find (no Service lock):",
                "service.users.find(args.name)" in src)
        self.assertNotIn(500, res["5 parallel deletes"][0] + res["5 parallel --finish"][0])

    def test_m2_migrate_old_databases(self):
        res = {}
        for label, ref in (("PR #12 users.db", "origin/claude/backend-users"),
                           ("PR #13 users.db", "origin/claude/backend-init")):
            old = extract_ref(ref)
            if old is None:
                res[label] = "ref not fetched"
                continue
            home = tmpdir("rt_mig_") / "h"
            e = clean_env(MAHIKI_HOME=home, MAHIKI_LOCAL_URL="http://127.0.0.1:9")
            e["PYTHONPATH"] = str(old)
            r = subprocess.run([PY, "-m", "mahiki", "adduser", "olduser"], cwd=old, env=e, capture_output=True, text=True)
            key = r.stdout.strip().split()[-1] if r.returncode == 0 else None
            cols = [row[1] for row in sqlite3.connect(home / "users.db").execute("PRAGMA table_info(users)")]
            subprocess.run([PY, "-m", "mahiki", "sign-journals", "--without-head"], cwd=REPO,
                           env=clean_env(MAHIKI_HOME=home), check=True, capture_output=True)  # the documented upgrade step
            s = Live(home=home)
            try:
                no_dev = s.client.req("POST", "/login", {"name": "olduser", "key": key}, device=None)[0]
                dev = s.new_device("olduser")
                st = s.client.req("POST", "/login", {"name": "olduser", "key": key}, device=dev)[0]
                after = [row[1] for row in sqlite3.connect(home / "users.db").execute("PRAGMA table_info(users)")]
            finally:
                s.stop()
            res[label] = (f"old columns {cols}", f"old key, no device yet -> {no_dev}",
                          f"old key after 'device add' on the new server -> {st}", f"columns now {after[-3:]}")
        # oldest shape: before session_gen existed
        home = tmpdir("rt_mig_") / "h"
        home.mkdir(parents=True)
        db = sqlite3.connect(home / "users.db")
        db.execute("CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,"
                   " key_hash TEXT NOT NULL, created REAL NOT NULL)")
        import hashlib

        db.execute("INSERT INTO users VALUES (?,?,?,?,?)", ("a" * 32, "ancient", "ancient",
                                                            hashlib.sha256(b"k_ancientkey").hexdigest(), 1.0))
        db.commit(); db.close()
        s = Live(home=home)
        try:
            dev = s.new_device("ancient")
            res["schema without session_gen"] = s.client.req("POST", "/login", {"name": "ancient", "key": "k_ancientkey"},
                                                             device=dev)[0]
        finally:
            s.stop()
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertTrue(all(("device add' on the new server -> 200" in str(v)) or v == 200 for v in res.values()))

    def test_m3_routes(self):
        s = self.own(InProc())
        c = s.client
        _, tok = c.user("alice")
        res = {
            "POST /tasks/stop": c.req("POST", "/tasks/stop", {}, token=tok),
            "POST /tasks/STOP": c.req("POST", "/tasks/STOP", {}, token=tok)[0],
            "PATCH /tasks/<id>": c.req("PATCH", "/tasks/" + "0" * 32, {}, token=tok)[0],
            "PUT /tasks/<id>": c.req("PUT", "/tasks/" + "0" * 32, {}, token=tok)[0],
            "GET /admin/users with bearer only": c.req("GET", "/admin/users", token=tok)[0],
            "POST /users with bearer only": c.req("POST", "/users", {"name": "x"}, token=tok)[0],
            "PUT /kill-switch with bearer only": c.req("PUT", "/kill-switch", {"engaged": True}, token=tok)[0],
            "GET /admin/users/ (trailing slash) bearer": c.req("GET", "/admin/users/", token=tok)[0],
            "GET //admin/users bearer": c.req("GET", "//admin/users", token=tok)[0],
            "GET /admin/users with Authorization: Bearer <admin key>": c.req(
                "GET", "/admin/users", headers={"Authorization": "Bearer " + s.admin_key})[0],
        }
        conn = http.client.HTTPConnection("127.0.0.1", s.port)
        conn.request("GET", "http://evil.example/api/v1/admin/users",
                     headers={"Host": "localhost", "X-Device-Key": s.client.admin_device})
        res["absolute-form target, no admin key"] = conn.getresponse().status
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertEqual(res["POST /tasks/stop"][0], 200)
        self.assertEqual(res["PATCH /tasks/<id>"], 405)
        bad = [k for k, v in res.items() if ("bearer" in k.lower() or "absolute" in k) and v not in (403, 404, 429)]
        self.assertEqual(bad, [])

    def test_m4_disable_and_delete_reach_tasks_and_approvals(self):
        s = self.own(InProc())
        c = s.client
        key, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        c.req("POST", "/tasks", task_body([W("keep.txt")]), token=tok)
        s.service.worker.run_once()
        c.req("POST", "/chat", {"message": "delete keep.txt"}, token=tok)
        pend = c.req("GET", "/approvals", token=tok)[1]["pending"][0]
        pid = pend["id"]
        ok = c.req("POST", f"/approvals/{pid}", {"decision": "approve", "key": key, "action_hash": ahash(pend["action"])}, token=tok)
        self.ev("approve with key and action_hash ->", ok)
        c.req("POST", "/admin/users/disable", {"name": "alice"}, admin=True)
        c.req("POST", "/admin/users/enable", {"name": "alice"}, admin=True)
        tok2 = c.login("alice", key)
        r = c.req("POST", "/chat", {"message": "delete keep.txt"}, token=tok2)[1]
        f = s.home / "users" / uid / "sandbox" / "keep.txt"
        self.ev(f"approve a delete, admin disable, admin enable, log in again, send it: {r['state']}; file deleted: {not f.exists()}")
        self.ev("the approval given before the disable " + ("was revoked by it" if f.exists() else "survived it"))
        self.assertTrue(f.exists(), "an approval given before a disable is still spendable after it")

    def test_m5_forget_then_state_calls(self):
        s = self.own(InProc())
        c = s.client
        _, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        c.req("POST", "/admin/users/delete", {"name": "alice", "confirm": "alice"}, admin=True)
        folder = s.home / "users" / uid
        gone = not folder.exists()
        res = {}
        for name in ("journal_for", "approvals_for", "file_lock"):
            try:
                getattr(s.service.workspaces, name)(uid)
                res[name] = "returned (no refusal)"
            except Exception as e:
                res[name] = "refused: " + type(e).__name__
        res["folder exists after the calls"] = folder.exists()
        self.ev(f"after admin delete (folder gone: {gone}):", res)
        self.assertFalse(folder.exists(), "state calls for a deleted user re-create the folder")
        self.assertTrue(all(v.startswith("refused") for k, v in res.items() if k != "folder exists after the calls"))

    def test_m6_trusted_proxy_xff_shapes(self):
        s = self.own(InProc(trusted_proxies=["127.0.0.1"]))
        checked = 0
        for i in range(60):
            conn = http.client.HTTPConnection("127.0.0.1", s.port)
            conn.putrequest("GET", "/api/v1/admin/users", skip_host=True)
            conn.putheader("Host", "localhost")
            conn.putheader("X-Admin-Key", "wrong")
            conn.putheader("X-Device-Key", s.client.admin_device)
            conn.putheader("X-Forwarded-For", f"198.51.100.{i}")  # attacker's own line
            conn.putheader("X-Forwarded-For", "203.0.113.7")  # what the proxy added as a second line
            conn.endheaders()
            if conn.getresponse().status == 403:
                checked += 1
        res = {"60 wrong keys, attacker XFF line first, proxy's real address on a 2nd line": f"{checked} checked (403)"}
        # garbage or empty XFF from the trusted proxy: every client falls back to the proxy's own bucket
        s2 = self.own(InProc(trusted_proxies=["127.0.0.1"]))
        for _ in range(5):
            s2.client.req("GET", "/admin/users", admin="wrong", headers={"X-Forwarded-For": "not-an-ip"})
        other = s2.client.req("GET", "/admin/users", admin="wrong", headers={"X-Forwarded-For": "203.0.113.50"})[0]
        empty = s2.client.req("GET", "/admin/users", admin="wrong", headers={"X-Forwarded-For": ""})[0]
        res["after 5 garbage-XFF misses: a different real client"] = other
        res["empty XFF (counts as the proxy itself)"] = empty
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertLessEqual(checked, 5, "the first X-Forwarded-For line is attacker-controlled when a proxy adds a second line")

    def test_m7_kill_switch_from_cli(self):
        s = self.own(Live())
        c = s.client
        _, tok = c.user("alice")
        for t in range(20):
            c.req("POST", "/tasks", task_body([W(f"k{t}_{i}") for i in range(50)], max_steps=50), token=tok)
        wait_for(lambda: any(t["steps_run"] > 0 for t in c.req("GET", "/tasks", token=tok)[1]["tasks"]), 10)
        r = s.cli("kill", "on")

        def steps():
            return sum(t["steps_run"] for t in c.req("GET", "/tasks", token=tok)[1]["tasks"])

        at = steps()
        time.sleep(2)
        later = steps()
        states = {t["state"] for t in c.req("GET", "/tasks", token=tok)[1]["tasks"]}
        self.ev(f"CLI kill on -> rc {r.returncode} {r.stdout.strip()[:60]!r}; steps when CLI returned {at}, 2 s later {later}; task states {states}")
        s.cli("kill", "off")
        self.assertLessEqual(later - at, 1)
        self.assertNotIn("queued", states)

    def test_m8_test_coverage_of_merge_points(self):
        r = subprocess.run([PY, "-m", "unittest"], cwd=REPO, capture_output=True, text=True, timeout=600)
        tail = r.stderr.strip().splitlines()[-3:]
        ran = re.search(r"Ran (\d+) tests", r.stderr)
        tests_src = "\n".join(p.read_text() for p in (REPO / "tests").glob("test_*.py"))
        found = {
            "delete/disable stops background tasks (M4)": bool(re.search(r"(delete_user|set_user_disabled)[\s\S]{0,600}(run_once|background)", tests_src)),
            "forget() then journal_for/approvals_for/file_lock refuse (M5)": bool(re.search(r"forget\([\s\S]{0,400}(journal_for|approvals_for|file_lock)", tests_src)),
            "two-process journal": "test_journal_stress" in " ".join(p.name for p in (REPO / "tests").glob("*.py")),
        }
        self.ev(f"python3 -m unittest: {ran.group(1) if ran else '?'} tests; {tail[-1] if tail else ''}")
        self.ev("tests present for:", found)
        self.assertEqual(r.returncode, 0, "the repo's own suite does not pass")
        self.assertTrue(all(found.values()), "no test covers these merge points")
