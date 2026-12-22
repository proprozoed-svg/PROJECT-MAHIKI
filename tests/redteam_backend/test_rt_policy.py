"""Policy, safe mode and audit summary (new in c92b1059 / 0e1da424): P1-P2. Not in the advisor
plan; added because they landed on the target branch during this run."""
from __future__ import annotations

import json
import os
import time

from harness import InProc, Live, task_body, wait_for
from rt import RTCase


def W(path):
    return {"tool": "fs.write", "args": {"path": path, "content": "x"}}


class Policy(RTCase):
    def test_p1_policy_fail_closed_and_cross_user(self):
        s = self.own(InProc())
        c = s.client
        _, ta = c.user("alice")
        _, tb = c.user("bob")
        uid = s.service.users.find("alice").id
        folder = s.home / "users" / uid
        res = {}
        c.req("POST", "/tasks", task_body([W("ok.txt")]), token=ta)
        s.service.worker.run_once()
        for label, writer in (
            ("invalid JSON", lambda p: p.write_text("{not json")),
            ("JSON array", lambda p: p.write_text("[]")),
            ("deny_tools as a string", lambda p: p.write_text(json.dumps({"deny_tools": "fs.write"}))),
            ("symlink to a valid file", lambda p: (p.with_name("real.json").write_text("{}"), p.symlink_to(p.with_name("real.json")))),
            ("a directory", lambda p: p.mkdir()),
            ("1 MB file", lambda p: p.write_text(" " * 1_000_000 + "{}")),
        ):
            p = folder / "policy.json"
            if p.is_symlink() or p.is_file():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
            writer(p)
            st, t = c.req("POST", "/tasks", task_body([W(f"after_{len(res)}.txt")]), token=ta)
            s.service.worker.run_once()
            row = c.req("GET", f"/tasks/{t['id']}", token=ta)[1] if st == 201 else {"state": f"create {st}"}
            view = c.req("GET", "/policy", token=ta)[1]
            res[label] = (row["state"], view.get("state"), str(view.get("problem"))[:50])
        p = folder / "policy.json"
        if p.is_dir():
            p.rmdir()
        elif p.exists() or p.is_symlink():
            p.unlink()
        for k, v in res.items():
            self.ev(f"policy.json {k}: tier-1 write -> {v[0]}; GET /policy -> {v[1]} {v[2]!r}")
        cross = {
            "bob GET /policy": c.req("GET", "/policy", token=tb)[1].get("state"),
            "bob GET /audit/summary tools": c.req("GET", "/audit/summary", token=tb)[1].get("tools"),
            "PUT /policy": c.req("PUT", "/policy", {"deny_tools": []}, token=ta)[0],
        }
        self.ev("cross-user and write checks:", cross)
        opened = [k for k, v in res.items() if v[0] == "done"]
        self.assertEqual(opened, [], "a broken policy.json did not fail closed")
        self.assertEqual(cross["PUT /policy"], 405)
        self.assertEqual(cross["bob GET /audit/summary tools"], [])

    def test_p2_safe_mode_from_cli_and_tampered_chain(self):
        s = self.own(Live())
        c = s.client
        _, tok = c.user("alice")
        c.req("POST", "/chat", {"message": "explain verbs"}, token=tok)
        r = s.cli("safe-mode", "on")
        st, t = c.req("POST", "/tasks", task_body([W("in_safe.txt")]), token=tok)
        time.sleep(1.5)
        state = c.req("GET", f"/tasks/{t['id']}", token=tok)[1]["state"] if st == 201 else f"create {st}"
        summ = c.req("GET", "/audit/summary", token=tok)[1]
        s.cli("safe-mode", "off")
        uid = next(p.name for p in (s.home / "users").iterdir() if (p / "journal.jsonl").exists())
        j = s.home / "users" / uid / "journal.jsonl"
        lines = j.read_text().splitlines()
        rec = json.loads(lines[0]); rec["event"] = "edited"
        j.write_text("\n".join([json.dumps(rec, sort_keys=True), *lines[1:]]) + "\n")
        chain = c.req("GET", "/audit/summary", token=tok)[1].get("chain_ok")
        self.ev(f"CLI safe-mode on -> rc {r.returncode} {(r.stdout + r.stderr).strip()[:70]!r}; a tier-1 task then -> {state};"
                f" summary safe_mode {summ.get('safe_mode')}")
        self.ev(f"edited the first line of the user's journal.jsonl: /audit/summary chain_ok -> {chain}")
        self.assertNotEqual(state, "done", "safe mode set from the CLI did not reach the running server")
        self.assertFalse(chain)
