"""Plain-language audit summary: counts from the user's own journal and audit file, the chain check,
isolation between users, the read-only API route, and the owner's command. Real gateway calls and a
real journal write the data; no real network."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.audit_summary import render, summarize
from mahiki.egress import EgressPolicy, edit_hosts
from mahiki.gateway import ToolGateway
from mahiki.journal import Journal
from mahiki.limits import RateLimits
from mahiki.service import Service
from tests.support import good_responder
from tests.support import device_headers

REPO = str(Path(__file__).resolve().parent.parent)
PUB = "93.184.216.34"


def resolver(host):
    return [PUB]


def transport(url, method, body, limit, pin_ip=None, headers=None):
    return 200, None, b"ok"


def populate(folder: Path) -> None:
    """Real activity: tool calls, one approval-free refusal, an egress allow and refusal, a rate limit."""
    folder.mkdir(parents=True, exist_ok=True)
    edit_hosts(folder, add="api.example.com")
    gw = ToolGateway(folder / "sandbox", audit_path=folder / "audit.jsonl",
                     egress=EgressPolicy(folder, resolver=resolver, transport=transport),
                     limits=RateLimits(folder))
    gw.call("t1", "fs.write", {"path": "a.txt", "content": "SECRET-BODY-TEXT"}, {"fs.write"})
    gw.call("t1", "fs.write", {"path": "b.txt", "content": "x"}, {"fs.write"})
    gw.call("t1", "fs.read", {"path": "a.txt"}, {"fs.read"})
    try:
        gw.call("t1", "fs.delete", {"path": "a.txt"}, {"fs.delete"})  # needs an approval: refused here
    except Exception:
        pass
    for _ in range(5):
        gw.call("t1", "net.fetch", {"url": "https://api.example.com/x"}, {"net.fetch"})
    try:
        gw.call("t1", "net.fetch", {"url": "https://evil.example.net/steal"}, {"net.fetch"})  # not listed
    except Exception:
        pass
    try:
        gw.call("t1", "net.fetch", {"url": "https://api.example.com/x"}, {"net.fetch"})  # 7th in a minute: limited
    except Exception:
        pass
    journal = Journal(folder / "journal.jsonl")
    journal.append("u", "chat", task_id="t1", state="done", specialist="study")
    journal.append("u", "approval_requested", approval_id=1, tool="fs.delete", task_id="t1")
    journal.append("u", "approval_decided", approval_id=1, decision="approve", tool="fs.delete")
    journal.append("u", "approval_used", approval_id=1, tool="fs.delete", task_id="t1")


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "ana"
        populate(self.folder)

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_tools_refusals_limits_egress_and_approvals(self):
        s = summarize(self.folder)
        self.assertEqual(s["tools"], {"fs.write": 2, "fs.read": 1, "net.fetch": 5})
        self.assertEqual(s["limit_refusals"], {"rate limit": 1})
        self.assertEqual(s["egress"]["hosts"]["api.example.com"], {"allowed": 5})
        # A name that is not on the owner's allow-list is never shown as text (N12): it counts under a placeholder.
        self.assertEqual(s["egress"]["hosts"]["(unlisted host)"], {"refused": 1})
        self.assertEqual(s["chat_turns"], 1)
        self.assertEqual(s["approvals"], {"asked": 1, "approved": 1, "denied": 0, "used": 1, "unanswered": 0})
        self.assertTrue(any("tier 3" in r for r in s["refused_calls"]))  # the fs.delete refusal is a plain denial
        self.assertTrue(s["chain"]["intact"])

    def test_plain_sentences_read_well(self):
        text = "\n".join(render(summarize(self.folder)))
        self.assertIn("Journal: intact", text)
        self.assertIn("Tools used: ", text)
        for part in ("fs.write 2", "fs.read 1", "net.fetch 5"):
            self.assertIn(part, text)
        self.assertIn("Approvals: asked 1, approved 1, denied 0, used 1, unanswered 0.", text)
        self.assertIn("Limit refusals: 1. rate limit 1.", text)
        self.assertIn("api.example.com (5 allowed, 0 refused)", text)
        self.assertIn("(unlisted host) (0 allowed, 1 refused)", text)

    def test_no_content_from_tool_arguments_or_bodies(self):
        blob = json.dumps(summarize(self.folder)) + "\n".join(render(summarize(self.folder)))
        self.assertNotIn("SECRET-BODY-TEXT", blob)
        self.assertNotIn("a.txt", blob)
        self.assertNotIn("https://api.example.com/x", blob, "paths are not shown, only host names")

    def test_broken_chain_is_reported(self):
        lines = (self.folder / "journal.jsonl").read_text().splitlines()
        lines[1] = lines[1].replace("approval_requested", "approval_granted")  # someone edits record 2
        (self.folder / "journal.jsonl").write_text("\n".join(lines) + "\n")
        s = summarize(self.folder)
        self.assertFalse(s["chain"]["intact"])
        self.assertEqual(s["chain"]["last_good_record"], 2, "the next record's link no longer matches")
        self.assertIn("Journal: BROKEN after record 2.", "\n".join(render(s)))

    def test_empty_folder_is_an_empty_summary(self):
        with tempfile.TemporaryDirectory() as empty:
            s = summarize(empty)
            self.assertEqual(s["tools"], {})
            self.assertIn("No remote hosts touched.", render(s))


class IsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.svc = Service(cls.tmp.name, ScriptedModel(good_responder))
        cls.ana, _ = cls.svc.users.create("Ana")
        cls.ben, _ = cls.svc.users.create("Ben")
        populate(cls.svc.workspaces.root / cls.ana.id)
        bens = cls.svc.workspaces.root / cls.ben.id
        populate(bens)
        edit_hosts(bens, add="other.example.com")
        gw = ToolGateway(bens / "sandbox", audit_path=bens / "audit.jsonl",
                         egress=EgressPolicy(bens, resolver=resolver, transport=transport))
        gw.call("tb", "net.fetch", {"url": "https://other.example.com/y"}, {"net.fetch"})  # Ben's own host
        task = cls.svc.create_task(cls.ana, {"goal": "x", "steps": [{"tool": "fs.write", "args": {}}],
                                             "grants": ["fs.write"]})
        cls.svc.background._log(task["id"], "approval_requested", "fs.write")
        cls.svc.background.db.commit()
        ben_task = cls.svc.create_task(cls.ben, {"goal": "y", "steps": [{"tool": "fs.write", "args": {}}],
                                                 "grants": ["fs.write"]})
        cls.svc.background._log(ben_task["id"], "approval_granted", "fs.write")
        cls.svc.background.db.commit()

    @classmethod
    def tearDownClass(cls):
        cls.svc.close()
        cls.tmp.cleanup()

    def test_each_user_sees_only_their_own_activity(self):
        ana = self.svc.audit_summary(self.ana)
        ben = self.svc.audit_summary(self.ben)
        self.assertNotIn("other.example.com", json.dumps(ana))
        self.assertIn("other.example.com", json.dumps(ben))
        self.assertNotIn("other.example.com", json.dumps(ana))

    def test_background_approvals_are_counted_per_owner(self):
        self.assertEqual(self.svc.audit_summary(self.ana)["approvals"]["asked"], 1 + 1)  # chat + own background
        self.assertEqual(self.svc.audit_summary(self.ana)["approvals"]["approved"], 1)  # only the chat approval
        self.assertEqual(self.svc.audit_summary(self.ben)["approvals"]["approved"], 2)  # chat + own background grant

    def test_a_user_cannot_see_another_users_background_events(self):
        ana_bg = self.svc.background.approval_events(self.ana.id)
        self.assertEqual(ana_bg.get("approval_granted", 0), 0)
        self.assertEqual(self.svc.background.approval_events(self.ben.id).get("approval_granted"), 1)

    def test_api_route_returns_only_the_signed_in_users_summary(self):
        server = make_server(self.svc, port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            import http.client
            def get(token=None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                headers = {"X-Requested-With": "mahiki", **device_headers(self.svc, token=token)}
                if token:
                    headers["Authorization"] = "Bearer " + token
                conn.request("GET", "/api/v1/audit/summary", headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                conn.close()
                return resp.status, data

            status, _ = get()
            self.assertEqual(status, 401, "no token, no summary")
            key = self.svc.users.create("Cy")[1]
            cy_token = self.svc.login("Cy", key)["token"]
            status, data = get(cy_token)
            self.assertEqual(status, 200)
            self.assertNotIn("other.example.com", data.decode())
            self.assertEqual(set(json.loads(data)), {"tools", "approvals", "denials", "egress_hosts",
                                                     "limit_refusals", "chain_ok", "safe_mode"})
            ben_token = self.svc.login("Ben", self.svc.users.reset_key("Ben")[1])["token"]
            status, data = get(ben_token)
            self.assertEqual(status, 200)
            body = json.loads(data)
            self.assertIn("other.example.com", body["egress_hosts"])
            self.assertTrue(body["chain_ok"])
            self.assertEqual(body["approvals"]["approved"], 2)
            self.assertIn({"name": "fs.write", "count": 2}, body["tools"])
        finally:
            server.shutdown()
            server.server_close()


class OwnerCommandTests(unittest.TestCase):
    def test_audit_command_prints_the_summary_in_a_real_process(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, MAHIKI_HOME=home)
            run = lambda *a: subprocess.run([sys.executable, "-m", "mahiki", *a], cwd=REPO, env=env,
                                            capture_output=True, text=True, timeout=60)
            self.assertEqual(run("adduser", "Dee").returncode, 0)
            out = run("audit", "--user", "Dee")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("Journal: intact", out.stdout)
            self.assertIn("No remote hosts touched.", out.stdout)
            self.assertEqual(run("audit", "--user", "Nobody").returncode, 1)


if __name__ == "__main__":
    unittest.main()
