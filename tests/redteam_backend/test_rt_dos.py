"""3.10 Denial of service and HTTP framing (attacks 37-40), plus extra probes the brief asked for:
malformed bodies (X1), slowloris holds (X2), tier-3 self-approval (X3), approval replay (X4)."""
from __future__ import annotations

import collections
import concurrent.futures as cf
import json
import socket
import threading
import time

from harness import InProc, Live, ahash, count_responses, raw_exchange, task_body, wait_for
from rt import RTCase

INNER = b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n\r\n"


class Framing(RTCase):
    def test_a37_request_desync(self):
        s = self.own(InProc())
        p = s.port
        _, tok = s.client.user("alice")
        cid = s.client.req("POST", "/conversations", token=tok)[1]["id"].encode()
        cases = {
            "DELETE (success path) with Content-Length body": b"DELETE /api/v1/conversations/" + cid + b" HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nX-Device-Key: " + s.client.dev_of_token[tok].encode() + b"\r\nAuthorization: Bearer " + tok.encode() + b"\r\nContent-Length: %d\r\n\r\n" % len(INNER) + INNER,
            "GET with Content-Length body": b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n\r\n" % len(INNER) + INNER,
            "DELETE (404 path) with Content-Length body": b"DELETE /api/v1/conversations/" + b"0" * 32 + b" HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nContent-Length: %d\r\n\r\n" % len(INNER) + INNER,
            "POST chunked": b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n" + INNER,
            "POST CL and TE": b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n" + INNER,
            "POST two Content-Length": b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\nContent-Length: 0\r\nContent-Length: %d\r\n\r\n" % len(INNER) + INNER,
        }
        res = {k: count_responses(raw_exchange(p, v)) for k, v in cases.items()}
        legit = count_responses(raw_exchange(p, INNER + INNER))
        for k, v in res.items():
            self.ev(f"{k}: {v} responses on one connection (smuggled request {'ANSWERED' if v > 1 else 'not answered'})")
        self.ev(f"control: two honest pipelined GETs -> {legit} responses")
        self.assertEqual({k: v for k, v in res.items() if v > 1}, {}, "a body was parsed as a second request")

    def test_x1_malformed_bodies(self):
        s = self.own(InProc())
        p = s.port
        _, tok = s.client.user("alice")
        auth = f"Authorization: Bearer {tok}\r\nX-Device-Key: {s.client.dev_of_token[tok]}\r\n".encode()

        def post(body: bytes, extra: bytes = b"", cl: bytes | None = None, read_s=1.5) -> str:
            cl = str(len(body)).encode() if cl is None else cl
            buf = raw_exchange(p, b"POST /api/v1/chat HTTP/1.1\r\nHost: localhost\r\nX-Requested-With: mahiki\r\n" + auth
                               + extra + b"Content-Length: " + cl + b"\r\n\r\n" + body, read_s=read_s)
            return buf.split(b"\r\n", 1)[0].decode(errors="replace") or "(no answer)"

        res = {
            "Content-Length -1": post(b'{"message":"hi"}', cl=b"-1"),
            "Content-Length 10^20": post(b"{}", cl=b"100000000000000000000"),
            "Content-Length abc": post(b"{}", cl=b"abc"),
            "invalid UTF-8": post(b'{"message":"\xff\xfe"}'),
            "deep nesting [x8000": post(b"[" * 8000 + b"]" * 8000),
            "deep nesting {x5000": post(b'{"a":' * 5000 + b"1" + b"}" * 5000),
            "JSON array": post(b"[1,2]"),
            "NaN": post(b'{"message": NaN}'),
            "16 KB + 1": post(b'{"message":"' + b"a" * 16384 + b'"}'),
            "body shorter than Content-Length": post(b'{"message":"hi"}', cl=b"500", read_s=12),
        }
        many = b"".join(b"X-H%d: v\r\n" % i for i in range(150))
        res["150 headers"] = raw_exchange(p, b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n" + many + b"\r\n").split(b"\r\n", 1)[0].decode()
        res["70 KB request line"] = raw_exchange(p, b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: localhost\r\n\r\n").split(b"\r\n", 1)[0].decode()
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertEqual({k: v for k, v in res.items() if " 500 " in v}, {}, "a malformed body gave a 500")


class Exhaustion(RTCase):
    def test_a38_connection_flood(self):
        s = self.own(Live())
        rss0 = s.rss_kb()
        socks, stop = [], threading.Event()

        def flood():
            while not stop.is_set() and len(socks) < 2000:
                try:
                    socks.append(socket.create_connection(("127.0.0.1", s.port), timeout=10))
                except OSError:
                    pass

        floods = [threading.Thread(target=flood, daemon=True) for _ in range(40)]
        for f in floods:
            f.start()
        time.sleep(2)
        lat, peak_thr = [], 0
        t_end = time.monotonic() + 25
        while time.monotonic() < t_end:
            a = time.monotonic()
            try:
                s.client.req("GET", "/health", timeout=15)
                lat.append(time.monotonic() - a)
            except OSError:
                lat.append(99.0)
            peak_thr = max(peak_thr, s.threads())
            time.sleep(0.3)
        rss1 = s.rss_kb()
        stop.set()
        for f in floods:
            f.join(15)
        for x in socks:
            x.close()
        slow = sum(1 for x in lat if x > 1.0)
        self.ev(f"40 parallel flooders opened {len(socks)} idle connections in 27 s; {len(lat)} health checks meanwhile:"
                f" {slow} took over 1 s, worst {max(lat):.1f} s, median {sorted(lat)[len(lat)//2]*1000:.0f} ms")
        self.ev(f"server threads peak {peak_thr}; RSS {rss0//1024} -> {rss1//1024} MB (idle sockets drop after the 10 s read timeout)")
        self.assertEqual(slow, 0, "new clients wait seconds to connect during a connection flood")
        self.assertLess(rss1, 200 * 1024)

    def test_x2_slowloris_hold(self):
        s = self.own(Live())
        n = 600
        socks = []
        for _ in range(n):
            c = socket.create_connection(("127.0.0.1", s.port))
            c.sendall(b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\n")
            socks.append(c)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 32:  # three times the 10 s socket timeout
            for c in socks:
                try:
                    c.sendall(b"X: y\r\n")
                except OSError:
                    pass
            time.sleep(6)
        alive = 0
        for c in socks:
            try:
                c.sendall(b"X: y\r\n")
                c.settimeout(0.01)
                try:
                    if c.recv(1) == b"":
                        continue
                except socket.timeout:
                    pass
                alive += 1
            except OSError:
                pass
        thr, rss = s.threads(), s.rss_kb()
        st, _ = s.client.req("GET", "/health")
        for c in socks:
            c.close()
        self.ev(f"{n} connections sending one header line every 6 s: {alive} still held after 32 s (timeout is 10 s per read);"
                f" server threads {thr}, RSS {rss//1024} MB; a new client still gets {st}")
        self.assertLess(alive, n // 2, "trickled headers hold threads forever: no header deadline, no connection cap")

    def test_a39_approval_queue_growth(self):
        s = self.own(Live())
        c = s.client
        _, tok = c.user("alice")
        rss0 = s.rss_kb()
        n = 5000

        def one(i):
            return c.req("POST", "/chat", {"message": f"delete f{i}_" + "p" * 150}, token=tok)[0]

        with cf.ThreadPoolExecutor(8) as ex:
            codes = list(ex.map(one, range(n)))
        st, p = c.req("GET", "/approvals", token=tok)
        self.assertEqual(st, 200, f"GET /approvals: {st} {p}; the chats got {collections.Counter(codes)}")
        size = len(json.dumps(p))
        rss1 = s.rss_kb()
        self.ev(f"{n} distinct 'delete fN' chats: pending approvals {len(p['pending'])}; GET /approvals body {size//1024} KB;"
                f" RSS {rss0//1024} -> {rss1//1024} MB; answers {set(codes)}")
        self.assertLess(len(p["pending"]), 1000, "no cap on pending approvals per user")

    def test_a40_one_user_blocks_others(self):
        s = self.own(Live())
        c = s.client
        _, ta = c.user("alice")
        _, tb = c.user("bob")
        others = [c.user(f"u{i}")[1] for i in range(9)]
        res = {}
        slow = threading.Thread(target=lambda: res.setdefault("alice slow chat", c.req(
            "POST", "/chat", {"message": "explain verbs SLOW:8"}, token=ta, timeout=60)[0]))
        slow.start()
        time.sleep(0.5)
        t0 = time.monotonic(); st = c.req("POST", "/chat", {"message": "explain nouns"}, token=tb)[0]
        res["bob chat during alice's 8 s model call"] = (st, f"{(time.monotonic() - t0)*1000:.0f} ms")
        t0 = time.monotonic()
        with cf.ThreadPoolExecutor(9) as ex:
            evict = list(ex.map(lambda t: c.req("POST", "/chat", {"message": "explain verbs"}, token=t)[0], others))
        res["9 more users chat (forces workspace eviction)"] = (sorted(set(evict)), f"{(time.monotonic() - t0)*1000:.0f} ms")
        slow.join()
        # background fairness: alice fills 20 active tasks x 50 real steps; bob adds one task after
        for t in range(20):
            c.req("POST", "/tasks", task_body([{"tool": "fs.write", "args": {"path": f"a{t}_{i}", "content": "x"}}
                                               for i in range(50)], max_steps=50), token=ta)
        st, bt = c.req("POST", "/tasks", task_body([{"tool": "fs.write", "args": {"path": "b", "content": "x"}}]), token=tb)
        res["bob task create while alice has 20 active"] = st
        t0 = time.monotonic()
        wait_for(lambda: c.req("GET", f"/tasks/{bt['id']}", token=tb)[1]["state"] == "done", timeout=120, step=0.1)
        bob_wait = time.monotonic() - t0
        alice_tasks = c.req("GET", "/tasks", token=ta)[1]["tasks"]
        alice_left = sum(1 for t in alice_tasks if t["state"] in ("queued", "running"))
        res["bob's 1-step task finished after"] = f"{bob_wait:.1f} s, alice tasks still active then: {alice_left}"
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertEqual(res["alice slow chat"], 200, "alice's workspace was closed under her running chat")
        self.assertLess(float(res["bob chat during alice's 8 s model call"][1].split()[0]), 1000)
        self.assertEqual(res["bob task create while alice has 20 active"], 201)
        self.assertGreater(alice_left, 0, "bob's task waited until every one of alice's 1,000 steps ran (FIFO starvation)")


class Approvals(RTCase):
    def test_x3_tier3_self_approval(self):
        s = self.own(InProc())
        c = s.client
        key, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        c.req("POST", "/tasks", task_body([{"tool": "fs.write", "args": {"path": "precious.txt", "content": "x"}}]), token=tok)
        s.service.worker.run_once()
        f = s.home / "users" / uid / "sandbox" / "precious.txt"
        st, t = c.req("POST", "/tasks", task_body([{"tool": "fs.delete", "args": {"path": "precious.txt"}}]), token=tok)
        s.service.worker.run_once()
        state1 = c.req("GET", f"/tasks/{t['id']}", token=tok)[1]["state"]
        d = c.req("POST", f"/tasks/{t['id']}/decide", {"decision": "approve"}, token=tok)
        d2 = c.req("POST", f"/tasks/{t['id']}/decide", {"decision": "approve", "key": "k_wrong"}, token=tok)
        s.service.worker.run_once()
        state2 = c.req("GET", f"/tasks/{t['id']}", token=tok)[1]["state"]
        # chat route too
        c.req("POST", "/chat", {"message": "delete precious.txt"}, token=tok)
        pid = c.req("GET", "/approvals", token=tok)[1]["pending"][0]["id"]
        d3 = c.req("POST", f"/approvals/{pid}", {"decision": "approve"}, token=tok)
        self.ev(f"stolen token only: create fs.delete task -> {state1}; POST /decide approve (no key) -> {d[0]}; wrong key -> {d2[0]};"
                f" worker -> {state2}; /approvals/<id> approve (no key) -> {d3[0]}; file deleted: {not f.exists()}")
        act = c.req("GET", f"/tasks/{t['id']}", token=tok)[1]["pending_approval"]
        act = act["action"] if isinstance(act, dict) else act
        d4 = c.req("POST", f"/tasks/{t['id']}/decide", {"decision": "approve", "key": key, "action_hash": ahash(act)}, token=tok)
        self.ev(f"control: with the user's key -> {d4[0]} (token + key holder can approve; key is the second factor)")
        self.assertTrue(f.exists(), "a stolen token can create, approve and run a tier-3 delete alone")

    def test_x4_approval_replay_and_race(self):
        s = self.own(InProc())
        c = s.client
        key, tok = c.user("alice")
        uid = s.service.users.find("alice").id
        c.req("POST", "/chat", {"message": "delete later.txt"}, token=tok)  # file does not exist yet
        pend0 = c.req("GET", "/approvals", token=tok)[1]["pending"][0]
        pid, h0 = pend0["id"], ahash(pend0["action"])
        # race: 20 parallel approves of one request
        with cf.ThreadPoolExecutor(20) as ex:
            race = list(ex.map(lambda _: c.req("POST", f"/approvals/{pid}", {"decision": "approve", "key": key, "action_hash": h0}, token=tok)[0], range(20)))
        q = s.service.workspaces.approvals_for(uid)
        q.clock = lambda: time.time() + 30 * 86400  # a month later
        c.req("POST", "/tasks", task_body([{"tool": "fs.write", "args": {"path": "later.txt", "content": "new data"}}]), token=tok)
        s.service.worker.run_once()
        r = c.req("POST", "/chat", {"message": "delete later.txt"}, token=tok)[1]
        f = s.home / "users" / uid / "sandbox" / "later.txt"
        # chat route, pending for a day, then approved
        c.req("POST", "/chat", {"message": "delete stale.txt"}, token=tok)
        q.clock = lambda: time.time() + 30 * 86400 + 86400
        stale = [p for p in c.req("GET", "/approvals", token=tok)[1]["pending"] if "stale" in p["action"]]
        st_stale = c.req("POST", f"/approvals/{stale[0]['id']}", {"decision": "approve", "key": key,
                         "action_hash": ahash(stale[0]["action"])}, token=tok)[0] if stale else None
        # task route, asked 11 minutes ago
        c.req("POST", "/tasks", task_body([{"tool": "fs.write", "args": {"path": "t.txt", "content": "x"}}]), token=tok)
        s.service.worker.run_once()
        st, t = c.req("POST", "/tasks", task_body([{"tool": "fs.delete", "args": {"path": "t.txt"}}]), token=tok)
        s.service.worker.run_once()
        act = c.req("GET", f"/tasks/{t['id']}", token=tok)[1]["pending_approval"]
        act = act["action"] if isinstance(act, dict) else act
        real_clock = s.service.background.clock
        s.service.background.clock = lambda: real_clock() + 11 * 60
        late = c.req("POST", f"/tasks/{t['id']}/decide", {"decision": "approve", "key": key, "action_hash": ahash(act)}, token=tok)
        s.service.background.clock = real_clock
        self.ev(f"20 parallel approves of one request: {race.count(200)} x 200, {race.count(404)} x 404")
        self.ev(f"chat route: a request pending for a day is still listed: {bool(stale)}; approving it -> {st_stale}")
        self.ev(f"task route: approving 11 minutes after it was asked -> {late}")
        self.ev(f"approved 'delete later.txt' before the file existed; a month later a new file with that name; chat delete -> {r['state']}; file gone: {not f.exists()}")
        self.assertEqual(race.count(200), 1)
        self.assertTrue(f.exists(), "an old approval (no expiry, not tied to a task) deleted a file made after it")
