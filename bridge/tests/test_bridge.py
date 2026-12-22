"""Tests for the Mahiki agent bridge. Run: python -m unittest discover -s bridge/tests -t bridge"""

import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from mahiki_bridge import Bridge, BridgeError, build_server
from mahiki_bridge import core
from mahiki_bridge import server as server_module
from mahiki_bridge.core import MAX_BODY_BYTES

TOKEN = "test-token-0123456789"


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.bridge = Bridge(":memory:", clock=self.clock, ttl=90)

    def tearDown(self):
        self.bridge.close()

    def agent(self, name, agent_id=None, state="idle"):
        a = self.bridge.register_agent(agent_id, name)
        self.bridge.heartbeat(a["id"], state=state)
        return a["id"]


class RegistryTests(BridgeTestCase):
    def test_register_and_reregister_keeps_history(self):
        self.bridge.register_agent("ag_a", "Research", role="scout", capabilities=["web"])
        again = self.bridge.register_agent("ag_a", "Research 2", role="scout")
        self.assertEqual(again["name"], "Research 2")
        self.assertEqual(len(self.bridge.list_agents()), 1)

    def test_generated_id_when_missing(self):
        a = self.bridge.register_agent(None, "Builder")
        self.assertTrue(a["id"].startswith("ag_"))

    def test_bad_ids_rejected(self):
        for bad in ["../etc", "a" * 65, "", "has space", 123]:
            with self.assertRaises(BridgeError) as ctx:
                self.bridge.register_agent(bad, "x")
            self.assertEqual(ctx.exception.status, 400)

    def test_heartbeat_unknown_agent_is_404_and_bad_state_is_400(self):
        with self.assertRaises(BridgeError) as ctx:
            self.bridge.heartbeat("ag_nope")
        self.assertEqual(ctx.exception.status, 404)
        a = self.agent("Builder", "ag_b")
        with self.assertRaises(BridgeError) as ctx:
            self.bridge.heartbeat(a, state="sleeping")
        self.assertEqual(ctx.exception.status, 400)


class LivenessAndOrbTests(BridgeTestCase):
    def setUp(self):
        super().setUp()
        self.task = self.bridge.create_task("Build login", task_id="tk_login")["id"]

    def test_orb_counts_only_live_working_members(self):
        w1 = self.agent("Builder", "ag_w1", state="working")
        w2 = self.agent("Tester", "ag_w2", state="working")
        idle = self.agent("Reviewer", "ag_idle", state="idle")
        for a in (w1, w2, idle):
            self.bridge.join_task(self.task, a)
        orb = self.bridge.orb(self.task)
        self.assertEqual(orb["schema"], "mahiki.orb.v1")
        self.assertEqual(orb["active_agent_count"], 2)
        self.assertEqual(orb["live_member_count"], 3)
        self.assertTrue(orb["busy"])

    def test_stale_heartbeat_stops_counting(self):
        self.agent("Builder", "ag_w1", state="working")
        self.bridge.join_task(self.task, "ag_w1")
        self.clock.advance(91)  # past the 90 s ttl
        orb = self.bridge.orb(self.task)
        self.assertEqual(orb["active_agent_count"], 0)
        self.assertEqual(orb["live_member_count"], 0)
        self.assertFalse(orb["agents"][0]["live"])
        self.assertFalse(orb["busy"])

    def test_heartbeat_at_ttl_boundary_is_still_live(self):
        self.agent("Builder", "ag_w1", state="working")
        self.bridge.join_task(self.task, "ag_w1")
        self.clock.advance(90)
        self.assertEqual(self.bridge.orb(self.task)["active_agent_count"], 1)

    def test_heartbeat_refreshes_liveness_and_activity(self):
        self.agent("Builder", "ag_w1", state="working")
        self.bridge.join_task(self.task, "ag_w1")
        self.clock.advance(80)
        self.bridge.heartbeat("ag_w1", state="working", activity="writing queue tests")
        self.clock.advance(80)
        orb = self.bridge.orb(self.task)
        self.assertEqual(orb["active_agent_count"], 1)
        self.assertEqual(orb["agents"][0]["activity"], "writing queue tests")

    def test_leave_task_removes_from_count(self):
        self.agent("Builder", "ag_w1", state="working")
        self.bridge.join_task(self.task, "ag_w1")
        orb = self.bridge.leave_task(self.task, "ag_w1")
        self.assertEqual(orb["active_agent_count"], 0)
        with self.assertRaises(BridgeError) as ctx:
            self.bridge.leave_task(self.task, "ag_w1")
        self.assertEqual(ctx.exception.status, 404)

    def test_orb_for_unknown_task_is_404(self):
        with self.assertRaises(BridgeError) as ctx:
            self.bridge.orb("tk_missing")
        self.assertEqual(ctx.exception.status, 404)

    def test_orbs_lists_open_tasks_only_by_default(self):
        self.bridge.create_task("Old", task_id="tk_old")
        self.bridge.set_task_status("tk_old", "done")
        ids = [o["task_id"] for o in self.bridge.orbs()]
        self.assertIn("tk_login", ids)
        self.assertNotIn("tk_old", ids)
        ids_all = [o["task_id"] for o in self.bridge.orbs(include_closed=True)]
        self.assertIn("tk_old", ids_all)


class TaskBoardTests(BridgeTestCase):
    def test_status_validation(self):
        self.bridge.create_task("Thing", task_id="tk_1")
        self.assertEqual(self.bridge.set_task_status("tk_1", "in_progress")["status"], "in_progress")
        with self.assertRaises(BridgeError):
            self.bridge.set_task_status("tk_1", "finished")
        with self.assertRaises(BridgeError):
            self.bridge.list_tasks("finished")

    def test_duplicate_task_is_409(self):
        self.bridge.create_task("Thing", task_id="tk_1")
        with self.assertRaises(BridgeError) as ctx:
            self.bridge.create_task("Thing again", task_id="tk_1")
        self.assertEqual(ctx.exception.status, 409)

    def test_member_count_reported(self):
        self.bridge.create_task("Thing", task_id="tk_1")
        self.agent("A", "ag_a")
        self.bridge.join_task("tk_1", "ag_a", role="builder")
        self.assertEqual(self.bridge.get_task("tk_1")["member_count"], 1)


class MessagingTests(BridgeTestCase):
    def setUp(self):
        super().setUp()
        self.bridge.create_task("Goal", task_id="tk_g")
        self.agent("Lead", "ag_lead")
        self.agent("Builder", "ag_build")
        self.agent("Tester", "ag_test")
        self.agent("Outsider", "ag_out")
        self.bridge.join_task("tk_g", "ag_build", role="builder")
        self.bridge.join_task("tk_g", "ag_test", role="tester")

    def ids(self, agent):
        return [m["id"] for m in self.bridge.inbox(agent)["messages"]]

    def test_directed_message_reaches_only_target(self):
        m = self.bridge.send_message("ag_lead", {"text": "ship it"}, kind="request", to_agent="ag_build")
        self.assertEqual(m["scope"], "agent")
        self.assertIn(m["id"], self.ids("ag_build"))
        self.assertNotIn(m["id"], self.ids("ag_test"))
        self.assertNotIn(m["id"], self.ids("ag_out"))

    def test_task_message_reaches_members_not_outsiders(self):
        m = self.bridge.send_message("ag_build", "tests green", kind="status", to_task="tk_g")
        self.assertEqual(m["scope"], "task")
        self.assertIn(m["id"], self.ids("ag_test"))
        self.assertNotIn(m["id"], self.ids("ag_lead"))  # lead is not a member of the task
        self.assertNotIn(m["id"], self.ids("ag_out"))

    def test_broadcast_reaches_everyone_but_sender(self):
        m = self.bridge.send_message("ag_lead", {"all": True}, kind="note")
        self.assertEqual(m["scope"], "broadcast")
        self.assertIn(m["id"], self.ids("ag_out"))
        self.assertNotIn(m["id"], self.ids("ag_lead"))

    def test_sender_never_sees_own_message(self):
        m = self.bridge.send_message("ag_build", "hi", to_task="tk_g")
        self.assertNotIn(m["id"], self.ids("ag_build"))

    def test_cursor_ack_moves_forward_only(self):
        first = self.bridge.send_message("ag_lead", "one", to_agent="ag_build")
        second = self.bridge.send_message("ag_lead", "two", to_agent="ag_build")
        self.assertEqual(self.bridge.ack("ag_build", first["seq"])["cursor"], first["seq"])
        self.assertEqual(self.ids("ag_build"), [second["id"]])
        self.assertEqual(self.bridge.ack("ag_build", 0)["cursor"], first["seq"])  # no going back
        self.bridge.ack("ag_build", second["seq"])
        self.assertEqual(self.ids("ag_build"), [])

    def test_inbox_limit_and_order(self):
        for i in range(5):
            self.bridge.send_message("ag_lead", i, to_agent="ag_build")
        page = self.bridge.inbox("ag_build", limit=2)["messages"]
        self.assertEqual([m["body"] for m in page], [0, 1])
        with self.assertRaises(BridgeError):
            self.bridge.inbox("ag_build", limit=0)

    def test_send_validation(self):
        cases = [
            dict(from_agent="ag_lead", body="x", to_agent="ag_build", to_task="tk_g"),  # both
            dict(from_agent="ag_lead", body=None),  # no body
            dict(from_agent="ag_lead", body="x", kind="shout"),  # bad kind
            dict(from_agent="ag_ghost", body="x"),  # unknown sender
            dict(from_agent="ag_lead", body="x", to_agent="ag_ghost"),  # unknown recipient
            dict(from_agent="ag_lead", body="x", to_task="tk_ghost"),  # unknown task
            dict(from_agent="ag_lead", body="x" * (MAX_BODY_BYTES + 1)),  # too big
        ]
        codes = []
        for kwargs in cases:
            with self.assertRaises(BridgeError) as ctx:
                self.bridge.send_message(**kwargs)
            codes.append(ctx.exception.status)
        self.assertEqual(codes, [400, 400, 400, 404, 404, 404, 413])

    def test_concurrent_sends_get_unique_sequence_numbers(self):
        def worker():
            for _ in range(10):
                self.bridge.send_message("ag_lead", "spam", to_agent="ag_build")

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        seqs = [m["seq"] for m in self.bridge.inbox("ag_build", limit=200)["messages"]]
        self.assertEqual(len(seqs), 50)
        self.assertEqual(len(set(seqs)), 50)


class PersistenceTests(unittest.TestCase):
    def test_state_survives_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bridge.db")
            b1 = Bridge(path)
            b1.register_agent("ag_a", "A")
            b1.create_task("T", task_id="tk_p")
            b1.join_task("tk_p", "ag_a")
            b1.close()
            b2 = Bridge(path)
            self.assertEqual(b2.get_task("tk_p")["member_count"], 1)
            b2.close()


class HttpTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = Bridge(":memory:")
        cls.server = build_server(cls.bridge, TOKEN, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.bridge.close()

    def call(self, method, path, payload=None, token=TOKEN, raw=None):
        data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())


class HttpTests(HttpTestCase):
    def test_health_needs_no_token(self):
        status, body = self.call("GET", "/v1/health", token=None)
        self.assertEqual((status, body["ok"]), (200, True))

    def test_auth_required(self):
        self.assertEqual(self.call("GET", "/v1/agents", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/v1/agents", token="wrong-token-0123456789")[0], 401)

    def test_full_flow_over_http(self):
        s, h1 = self.call("POST", "/v1/agents", {"id": "ag_h1", "name": "Builder", "role": "builder"})
        self.assertEqual(s, 201)
        h1, h2 = h1["token"], self.call("POST", "/v1/agents", {"id": "ag_h2", "name": "Tester"})[1]["token"]
        s, task = self.call("POST", "/v1/tasks", {"id": "tk_h", "label": "Ship bridge"})
        self.assertEqual((s, task["status"]), (201, "open"))
        self.assertEqual(self.call("POST", "/v1/tasks/tk_h/members", {"agent_id": "ag_h1", "role": "builder"})[0], 200)
        self.assertEqual(self.call("POST", "/v1/tasks/tk_h/members", {"agent_id": "ag_h2"})[0], 200)
        self.call("POST", "/v1/agents/ag_h1/heartbeat", {"state": "working", "activity": "coding"}, token=h1)
        self.call("POST", "/v1/agents/ag_h2/heartbeat", {"state": "waiting"}, token=h2)

        s, orb = self.call("GET", "/v1/tasks/tk_h/orb")
        self.assertEqual(s, 200)
        self.assertEqual(orb["active_agent_count"], 1)
        self.assertEqual(orb["live_member_count"], 2)

        s, msg = self.call("POST", "/v1/messages", {
            "from_agent": "ag_h1", "body": {"text": "review please"}, "kind": "request", "to_task": "tk_h"}, token=h1)
        self.assertEqual((s, msg["scope"]), (201, "task"))

        s, inbox = self.call("GET", "/v1/agents/ag_h2/inbox", token=h2)
        self.assertEqual(s, 200)
        self.assertEqual([m["id"] for m in inbox["messages"]], [msg["id"]])
        self.assertEqual(self.call("POST", "/v1/agents/ag_h2/ack", {"seq": msg["seq"]}, token=h2)[1]["cursor"], msg["seq"])
        self.assertEqual(self.call("GET", "/v1/agents/ag_h2/inbox", token=h2)[1]["messages"], [])

        s, orbs = self.call("GET", "/v1/orbs")
        self.assertEqual(s, 200)
        self.assertEqual(orbs["schema"], "mahiki.orb.v1")
        self.assertIn("tk_h", [o["task_id"] for o in orbs["orbs"]])

        self.assertEqual(self.call("PATCH", "/v1/tasks/tk_h", {"status": "done"})[1]["status"], "done")
        self.assertEqual(self.call("DELETE", "/v1/tasks/tk_h/members/ag_h2")[0], 200)

    def test_errors_map_to_status_codes(self):
        self.assertEqual(self.call("GET", "/v1/tasks/tk_none")[0], 404)
        self.assertEqual(self.call("POST", "/v1/tasks", {"label": ""})[0], 400)
        self.assertEqual(self.call("GET", "/v1/nowhere")[0], 404)
        self.assertEqual(self.call("PUT", "/v1/tasks")[0], 405)
        self.assertEqual(self.call("POST", "/v1/tasks", raw=b"{not json")[0], 400)
        self.assertEqual(self.call("POST", "/v1/tasks", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.call("POST", "/v1/tasks", raw=b"x" * (70 * 1024))[0], 413)

    def test_bad_inbox_limit_is_400(self):
        self.call("POST", "/v1/agents", {"id": "ag_lim", "name": "L"})
        self.assertEqual(self.call("GET", "/v1/agents/ag_lim/inbox?limit=abc")[0], 400)

    def test_short_token_refused_at_build_time(self):
        with self.assertRaises(ValueError):
            build_server(Bridge(":memory:"), "short", "127.0.0.1", 0)


class AgentTokenTests(HttpTestCase):
    """Every agent has its own token, so none can act as another."""

    def setUp(self):
        self.tokens = {}
        for name in "abc":
            status, agent = self.call("POST", "/v1/agents", {"id": name, "name": name})
            self.tokens[name] = agent.get("token") or self.call("POST", f"/v1/agents/{name}/token")[1]["token"]
        if self.call("GET", "/v1/tasks/tk_t")[0] == 404:
            self.call("POST", "/v1/tasks", {"id": "tk_t", "label": "T"})
            self.call("POST", "/v1/tasks/tk_t/members", {"agent_id": "a"})

    def act(self, who, *request):
        return self.call(*request, token=self.tokens[who])[0]

    def test_an_agent_cannot_act_as_another(self):
        for request in (("POST", "/v1/messages", {"from_agent": "a", "body": "x"}), ("POST", "/v1/agents/a/ack", {"seq": 1}),
                        ("POST", "/v1/agents/a/heartbeat", {"state": "done"}), ("GET", "/v1/agents/a/inbox"),
                        ("POST", "/v1/tasks/tk_t/members", {"agent_id": "c"}), ("DELETE", "/v1/tasks/tk_t"), ("DELETE", "/v1/tasks/tk_t/members/a"),
                        ("PATCH", "/v1/tasks/tk_t", {"status": "cancelled"}), ("POST", "/v1/agents", {"id": "a", "name": "x"}),
                        ("POST", "/v1/agents", {"id": "new", "name": "x"}), ("POST", "/v1/agents/a/token"),
                        ("POST", "/v1/agents/c/token")):
            self.assertEqual(self.act("c", *request), 403, request)

    def test_an_agent_can_do_its_own_work(self):
        for status, *request in ((201, "POST", "/v1/messages", {"body": "no name needed", "to_agent": "b"}),
                                 (201, "POST", "/v1/messages", {"from_agent": "a", "body": "x"}),
                                 (200, "POST", "/v1/agents/a/heartbeat", {"state": "working"}), (200, "GET", "/v1/agents/a/inbox"),
                                 (200, "POST", "/v1/agents/a/ack", {"seq": 0}), (200, "GET", "/v1/orbs"), (200, "GET", "/v1/agents"),
                                 (200, "PATCH", "/v1/tasks/tk_t", {"status": "blocked"})):
            self.assertEqual(self.act("a", *request), status, request)

    def test_the_family_token_reads_an_inbox_but_does_not_speak_or_ack(self):
        self.assertEqual(self.call("GET", "/v1/agents/a/inbox")[0], 200)
        self.assertEqual(self.call("POST", "/v1/messages", {"from_agent": "a", "body": "x"})[0], 403)
        self.assertEqual(self.call("POST", "/v1/agents/a/ack", {"seq": 1})[0], 403)

    def test_the_agent_that_made_a_task_runs_it(self):
        self.assertEqual(self.act("b", "POST", "/v1/tasks", {"id": "tk_b", "label": "B"}), 201)
        self.assertEqual(self.act("b", "PATCH", "/v1/tasks/tk_b", {"status": "blocked"}), 200)
        self.assertEqual(self.act("b", "POST", "/v1/tasks/tk_b/members", {"agent_id": "c"}), 200)
        self.assertEqual(self.act("c", "POST", "/v1/messages", {"body": "x", "to_task": "tk_b"}), 201)
        self.assertEqual(self.act("c", "DELETE", "/v1/tasks/tk_b"), 403)
        self.assertEqual(self.act("a", "DELETE", "/v1/tasks/tk_b/members/c"), 403)
        self.assertEqual(self.act("c", "DELETE", "/v1/tasks/tk_b/members/c"), 200)
        self.assertEqual(self.act("b", "DELETE", "/v1/tasks/tk_b"), 409)  # c wrote in it
        self.assertEqual(self.call("DELETE", "/v1/tasks/tk_b")[0], 200)
        self.assertEqual(self.call("GET", "/v1/tasks/tk_b")[0], 404)
        self.assertEqual(self.act("b", "DELETE", "/v1/tasks/tk_b"), 404)

    def test_a_removed_member_still_gets_what_was_sent_before(self):
        self.act("b", "POST", "/v1/tasks", {"id": "tk_r", "label": "R"})
        self.act("b", "POST", "/v1/tasks/tk_r/members", {"agent_id": "c"})
        self.act("a", "POST", "/v1/messages", {"body": "stop", "to_task": "tk_r"})
        self.assertEqual(self.act("b", "DELETE", "/v1/tasks/tk_r/members/c"), 200)
        self.act("a", "POST", "/v1/messages", {"body": "not for c", "to_task": "tk_r"})

        def bodies():
            return [m["body"] for m in self.call("GET", "/v1/agents/c/inbox", token=self.tokens["c"])[1]["messages"]
                    if m["to_task"] == "tk_r"]
        self.assertEqual(bodies(), ["stop"])
        self.act("b", "POST", "/v1/tasks/tk_r/members", {"agent_id": "c"})
        self.assertEqual(bodies(), ["stop", "not for c"])
        self.assertEqual(self.call("DELETE", "/v1/tasks/tk_r")[0], 200)

    def test_one_agent_cannot_fill_the_board(self):
        with mock.patch.object(core, "MAX_TASKS_PER_AGENT", 2):
            got = [self.act("c", "POST", "/v1/tasks", {"id": f"tk_c{n}", "label": "x"}) for n in range(3)]
            self.assertEqual(got, [201, 201, 429])
            self.assertEqual(self.act("c", "DELETE", "/v1/tasks/tk_c0"), 200)
            self.assertEqual(self.act("c", "POST", "/v1/tasks", {"label": "x"}), 201)
            self.assertEqual(self.call("POST", "/v1/tasks", {"label": "the owner's"})[0], 201)

    def test_a_token_is_shown_once_and_a_new_one_ends_the_old(self):
        again = self.call("POST", "/v1/agents", {"id": "a", "name": "A"})[1]
        self.assertNotIn("token", again)
        new = self.call("POST", "/v1/agents/a/token")[1]["token"]
        self.assertEqual(self.act("a", "GET", "/v1/agents"), 401)
        self.assertEqual(self.call("GET", "/v1/agents", token=new)[0], 200)
        self.assertNotIn(new, json.dumps(self.call("GET", "/v1/agents")[1]))

    def test_wrong_tokens_are_limited_and_agents_go_on(self):
        with mock.patch.object(server_module, "WRONG_TOKENS_PER_MINUTE", 5), contextlib.redirect_stderr(io.StringIO()) as log:
            server = build_server(self.bridge, TOKEN, port=0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            with mock.patch.object(self, "base", f"http://127.0.0.1:{server.server_address[1]}", create=True):
                got = [self.call("GET", "/v1/agents", token=f"wrong-{n:020d}")[0] for n in range(7)]
                self.assertEqual(got, [401] * 5 + [429] * 2)
                self.assertEqual(self.call("GET", "/v1/agents")[0], 200)  # others on this address are not locked out
                self.assertEqual(self.act("a", "GET", "/v1/agents"), 200)
        self.assertEqual(log.getvalue().count("wrong token"), 2)
        self.assertNotIn("wrong-0", log.getvalue())


class HardeningTests(BridgeTestCase):
    def refused(self, status, call, *args, **kwargs):
        with self.assertRaises(BridgeError) as ctx:
            call(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status)

    def test_an_ack_past_the_end_does_not_hide_later_messages(self):
        a, b = self.agent("A", "ag_a"), self.agent("B", "ag_b")
        self.bridge.send_message(a, "one")
        self.assertEqual(self.bridge.ack(b, 10 ** 30)["cursor"], 1)
        self.bridge.send_message(a, "two")
        self.assertEqual([m["body"] for m in self.bridge.inbox(b)["messages"]], ["two"])

    def test_hidden_characters_are_refused_and_other_scripts_are_not(self):
        for bad in ("\u202egpj.exe", "Ma\u200bhiki", "\x1b[2J", "a\nb", "a\u200db", "\u2028"):
            self.refused(400, self.bridge.register_agent, "ag_x", bad)
        agent = self.bridge.register_agent("ag_x", "\u0915\u094d\u200d\u0937 \U0001f468\u200d\U0001f4bb")["id"]
        self.refused(400, self.bridge.heartbeat, agent, "working", "a\x07")
        self.bridge.create_task("T", "line one\nline two")

    def test_messages_have_a_rate_and_each_sender_only_pushes_out_its_own(self):
        a, b, c = (self.agent(n, f"ag_{n}") for n in "abc")
        with mock.patch.object(core, "MESSAGES_PER_MINUTE", 3), mock.patch.object(core, "MAX_KEPT_PER_SENDER", 4):
            self.bridge.send_message(b, "stop")
            for n in range(9):
                self.bridge.send_message(a, n)
                if n % 3 == 2:
                    self.refused(429, self.bridge.send_message, a, "more")
                    self.clock.advance(61)
        self.assertEqual([m["body"] for m in self.bridge.inbox(c)["messages"]], ["stop", 5, 6, 7, 8])

    def test_the_board_has_a_limit(self):
        with mock.patch.object(core, "MAX_TASKS", 1):
            self.bridge.create_task("one")
            self.refused(507, self.bridge.create_task, "two")

    def test_a_file_from_before_agent_tokens_still_opens(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "b.db")
            bridge = Bridge(path)
            bridge.register_agent("ag_a", "A")
            bridge._db.execute("ALTER TABLE agents DROP COLUMN token_hash")
            bridge._db.execute("ALTER TABLE tasks DROP COLUMN created_by")
            bridge.close()
            bridge = Bridge(path)
            self.assertEqual(bridge.agent_for_token(bridge.issue_token("ag_a")), "ag_a")
            bridge.close()

    def test_wrong_types_and_unsendable_text_are_400(self):
        a, task = self.agent("A", "ag_a"), self.bridge.create_task("T", task_id="tk")["id"]
        for bad in ([], {}, 1, None):
            self.refused(400, self.bridge.heartbeat, a, bad)
            self.refused(400, self.bridge.set_task_status, task, bad)
            self.refused(400, self.bridge.send_message, a, "x", bad)
        self.refused(400, self.bridge.register_agent, "ag_a\n", "x")
        self.refused(400, self.bridge.register_agent, "ag_x", "\ud800")
        nested = []
        for _ in range(100_000):
            nested = [nested]
        for bad in (float("nan"), {"x": float("inf")}, "\ud800", nested):
            self.refused(400, self.bridge.send_message, a, bad)

    def test_a_clock_set_back_does_not_keep_an_agent_live(self):
        self.agent("A", "ag_a", state="working")
        self.clock.advance(-3600)
        self.assertFalse(self.bridge.get_agent("ag_a")["live"])

    @unittest.skipIf(os.name == "nt", "no POSIX modes")
    def test_the_database_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "b.db")
            bridge = Bridge(path)
            bridge.register_agent("ag_a", "A")
            for name in os.listdir(d):
                self.assertEqual(os.stat(os.path.join(d, name)).st_mode & 0o077, 0, name)
            bridge.close()

    def test_serve_refuses_a_shared_network_unless_told(self):
        from mahiki_bridge.__main__ import main
        with mock.patch.dict(os.environ, {"MAHIKI_BRIDGE_TOKEN": "0123456789abcdef" * 2}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["serve", "--host", "0.0.0.0", "--db", ":memory:"]), 2)
        self.assertIn("--accept-plain-http", err.getvalue())


    def test_serve_refuses_a_token_that_can_be_guessed(self):
        from mahiki_bridge.__main__ import main
        for token in ("", "x" * 40, " " * 40, "abc" * 12, "short-but-random-8Zq1", "correct horse battery staple and more"):
            with self.subTest(token), mock.patch.dict(os.environ, {"MAHIKI_BRIDGE_TOKEN": token}), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["serve", "--db", ":memory:", "--host", "0.0.0.0"]), 2)
                self.assertIn("random secret", err.getvalue())


class RequestFramingTests(unittest.TestCase):
    """A body the server did not read must never be taken for the next request on the connection."""

    def setUp(self):
        self.bridge = Bridge(":memory:")
        self.server = build_server(self.bridge, TOKEN, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.bridge.close()

    def talk(self, raw: bytes) -> bytes:
        with socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(raw)
            sock.shutdown(socket.SHUT_WR)
            out = b""
            while chunk := sock.recv(65536):
                out += chunk
        return out

    def test_a_hidden_second_request_is_never_answered(self):
        inner = b"GET /v1/health HTTP/1.1\r\nHost: x\r\n\r\n"
        auth = b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
        size = b"Content-Length: %d\r\n" % len(inner)
        cases = {
            "no token": (b"POST /v1/agents", size),
            "no route": (b"POST /v1/nothing", auth + size),
            "wrong method": (b"PUT /v1/agents", auth + size),
            "GET with a body": (b"GET /v1/agents", auth + size),
            "health with a body": (b"GET /v1/health", size),
            "chunked": (b"POST /v1/agents", auth + b"Transfer-Encoding: chunked\r\n"),
            "space before the colon": (b"POST /v1/agents", auth + b"Content-Length : %d\r\n" % len(inner)),
            "folded header": (b"GET /v1/agents", auth + b"X: a\r\n b\r\n"),
            "two lengths": (b"POST /v1/agents", auth + b"Content-Length: 0\r\n" + size),
            "odd length": (b"POST /v1/agents", auth + b"Content-Length: +0\r\n"),
            "too large": (b"POST /v1/agents", auth + b"Content-Length: 99999999\r\n"),
        }
        for name, (line, headers) in cases.items():
            with self.subTest(name):
                reply = self.talk(line + b" HTTP/1.1\r\nHost: x\r\n" + headers + b"\r\n" + inner)
                self.assertEqual(reply.count(b"HTTP/1.1 "), 1, reply)
                self.assertIn(b"Connection: close", reply)

    def test_ordinary_requests_still_share_a_connection(self):
        auth = b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
        body = b'{"id": "ag_a", "name": "A"}'
        post = b"POST /v1/agents HTTP/1.1\r\nHost: x\r\n" + auth + b"Content-Length: %d\r\n\r\n" % len(body) + body
        reply = self.talk(post + b"GET /v1/agents HTTP/1.1\r\nHost: x\r\n" + auth + b"\r\n")
        self.assertEqual(reply.count(b"HTTP/1.1 20"), 2, reply)

    def silent(self, count):
        socks = [socket.create_connection(self.server.server_address, timeout=5) for _ in range(count)]
        for sock in socks:
            self.addCleanup(sock.close)
        return socks

    def test_silent_connections_make_room_for_a_real_one(self):
        before = threading.active_count()
        with mock.patch.object(server_module, "MAX_CONNECTIONS", 5):
            self.silent(30)
            self.assertIn(b"200 OK", self.talk(b"GET /v1/health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"))
            time.sleep(0.3)
            self.assertLessEqual(threading.active_count() - before, 6)

    def test_a_slow_drip_is_cut_off(self):
        self.server.RequestHandlerClass.timeout = 1
        sock, = self.silent(1)
        sock.settimeout(0.1)
        start, open_ = time.monotonic(), True
        with contextlib.suppress(ConnectionError):
            while open_ and time.monotonic() - start < 6:
                sock.sendall(b"X")
                with contextlib.suppress(TimeoutError):
                    open_ = sock.recv(1) != b""
        self.assertLess(time.monotonic() - start, 4)

    def test_part_of_a_cut_off_request_is_not_carried_out(self):
        auth = b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
        with mock.patch.object(server_module, "MAX_CONNECTIONS", 1):
            sock, = self.silent(1)
            sock.sendall(b"PATCH /v1/tasks/tk HTTP/1.1\r\n" + auth)
            time.sleep(0.2)
            self.silent(1)
            self.assertEqual(sock.recv(100), b"")

    def test_deep_nesting_is_400(self):
        body = b'{"from_agent": "a", "body": ' + b"[" * 30_000 + b"]" * 30_000 + b"}"
        reply = self.talk(b"POST /v1/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode()
                          + b"\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        self.assertIn(b"HTTP/1.1 400", reply)


if __name__ == "__main__":
    unittest.main()
