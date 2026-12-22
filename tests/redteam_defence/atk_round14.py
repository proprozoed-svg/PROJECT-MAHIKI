"""Group P: attacks on the round 13 fixes (PR #34, written against f2c879e4)."""
from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
import threading
import time

import atk_bridge
from atk_round13 import notices, used_home
from atk_writeahead import PHONE, PowerCut, alerts, cut, fail_at, folder, quiet
from common import ATTACKER, JOURNAL_KEY, PROBES, ROOT, Box, box, probe
from mahiki.admin_key import AdminKeys
from mahiki.background import validate_new_task
from mahiki.backup import create_backup, restore_backup
from mahiki.journal import head_path
from mahiki.notify import FakeNotifier, Transient
from mahiki.notify_store import Contact

PROBES.clear()  # the files imported for their helpers run as groups of their own


def _rotations(error):
    """Every way one rotation can break. Yields (step, already rotated before, state is usable)."""
    for rotated in (False, True):
        for n in range(1, 12):
            with folder() as tmp:
                keys = AdminKeys(tmp)
                if rotated:
                    keys.rotate()
                before, got = keys.stored_digest(), []
                reached, _ = fail_at(n, lambda: got.append(keys.rotate()), error)
                yield n, rotated, bool(got) or keys.stored_digest() == before
                if not reached:
                    break


@probe("P01", "Low", "A full disk while the admin key is changed leaves no working admin key")
def p01():
    bad = [f"step {n}, rotated before: {r}" for n, r, ok in _rotations(OSError(errno.ENOSPC, "full")) if not ok]
    assert not bad, "; ".join(bad)


@probe("P02", "Low", "A power cut while the admin key is changed leaves no working admin key")
def p02():
    bad = [f"step {n}, rotated before: {r}" for n, r, ok in _rotations(PowerCut()) if not ok]
    assert not bad, ("; ".join(bad) + ": the old key is refused and the new one was never shown. "
                     "A new rotation on the server itself repairs it")


@probe("P03", "Medium", "A key reset with several things broken loses the key, or leaves tasks or approvals alive")
def p03():
    bad = []
    for opened in (False, True):
        for broken in ("journal", "tasks", "note", "journal and note"):
            with folder() as tmp, quiet():
                uid = used_home(tmp / "home")
                b = Box(tmp / "home")
                try:
                    queue = None
                    if opened:
                        b.svc.workspaces.for_user(uid)
                        queue = b.svc.workspaces.approvals_for(uid)
                        queue.approver("t", "payment.intent", {"n": 1})
                        assert queue.pending(), "setup: nothing waits"
                    if "journal" in broken:
                        cut(tmp / "home" / "users" / uid / "journal.jsonl")
                    b.svc.background.create(uid, validate_new_task({"goal": "later", "grants": ["fs.write"], "steps": [
                        {"tool": "fs.write", "args": {"path": "a", "content": "x"}}]}))

                    def broke(*a, **k):
                        raise OSError(errno.ENOSPC, "full")
                    if broken == "tasks":
                        b.svc.background.stop_owner = broke
                    from mahiki import service
                    real = service.record_change
                    if "note" in broken:
                        service.record_change = broke
                    try:
                        key = b.svc.reset_key("Ana")["key"]
                    except Exception as exc:
                        bad.append(f"{broken}, opened={opened}: no key ({type(exc).__name__})")
                        continue
                    finally:
                        service.record_change = real
                    if not b.svc.users.check_key(uid, key):
                        bad.append(f"{broken}: the key shown does not work")
                    if broken != "tasks" and uid in b.svc.background.active_owners():
                        bad.append(f"{broken}, opened={opened}: tasks go on")
                    if queue is not None and queue.pending():
                        bad.append(f"{broken}: approvals still wait")
                finally:
                    b.close()
    assert not bad, "; ".join(bad)


@probe("P04", "Medium", "A backup restored beside the original locks one of them, or raises a false alarm")
def p04():
    with folder() as tmp:
        used_home(tmp / "home")
        archive = create_backup(tmp / "home", tmp / "backups", key=JOURNAL_KEY)
        used = Box(tmp / "home")
        try:
            used.svc.create_user("Ben")
        finally:
            used.close()
        restore_backup(archive, tmp / "copy", key=JOURNAL_KEY)
        bad = []
        for name in ("copy", "home", "copy", "home", "copy"):
            try:
                b = Box(tmp / name)
                try:
                    b.svc.create_user(f"New{time.time_ns()}")
                    details = b.svc.quarantine_logs()["details"]
                finally:
                    b.close()
                if details:
                    bad.append(f"{name}: false alarm {details}"[:200])
            except Exception as exc:
                bad.append(f"{name}: {type(exc).__name__}: {exc}"[:200])
        assert not bad, "; ".join(bad)


@probe("P05", "Medium", "Delete logs and home.id with something else left at the old place: nothing is noticed")
def p05():
    bad = []
    for left in ("nothing", "an empty folder", "an empty users.db", "a full copy", "another family", "a file"):
        with folder() as tmp:
            uid = used_home(tmp / "home")
            shutil.copytree(tmp / "home", tmp / "moved")
            for p in (tmp / "moved" / "auth.jsonl", tmp / "moved" / "users" / uid / "journal.jsonl"):
                p.unlink()
                head_path(p).unlink()
            (tmp / "moved" / "home.id").unlink()
            if left != "a full copy":
                shutil.rmtree(tmp / "home")
            if left in ("an empty folder", "an empty users.db"):
                (tmp / "home").mkdir()
            if left == "an empty users.db":
                (tmp / "home" / "users.db").touch()
            if left == "another family":
                used_home(tmp / "elsewhere", "Eve")
                shutil.copytree(tmp / "elsewhere", tmp / "home")
            if left == "a file":
                (tmp / "home").touch()
            if not notices(tmp / "moved"):
                bad.append(left)
    assert not bad, "left behind: " + ", ".join(bad)


def outage(hours, maybe_sent):
    """One attack alert while the gateway is down for some hours. Returns (texts sent, tries, status, journal events)."""
    with box() as b, quiet():
        b.user()

        class Down(FakeNotifier):
            tries = 0

            def send(self, *a, **k):
                self.tries += 1
                if now[0] < start + 3600 * hours:
                    raise Transient("provider answered 503", maybe_sent=maybe_sent)
                return super().send(*a, **k)
        phone, now = Down(), [time.time()]
        start = now[0]
        alerts(b, phone)
        b.svc.notify.clock = lambda: now[0]
        assert b.svc.notify.security_alert({"kind": "banned", "address": ATTACKER}) == "queued"
        for step in range(0, 80 * 60, 10):
            now[0] = start + 60 * step
            b.svc.notify.flush(now[0])
        events = [json.loads(x)["event"] for x in (b.root / "auth.jsonl").read_text().splitlines()]
        return len(phone.sent), phone.tries, b.svc.status()["alerts"]["undelivered"], events.count("alerts_undelivered")


@probe("P06", "Medium", "An attack alert is lost in a long outage without anyone being told")
def p06():
    bad = []
    for hours, maybe in ((0.5, True), (6, True), (18, True), (60, False), (30, True), (100, False)):
        sent, tries, status, noted = outage(hours, maybe)
        if not (sent == 1 and status == 0 or sent == 0 and status == 1 and noted == 1):
            bad.append(f"{hours} h: sent {sent}, status {status}, log lines {noted}")
        if maybe and hours <= 18 and sent != 1:
            bad.append(f"{hours} h: given up")
        if maybe and tries > 5:
            bad.append(f"{hours} h: {tries} tries")
    assert not bad, "; ".join(bad)


@probe("P07", "Low", "The owner's own choices (alerts off, account deleted) show up as lost attack alerts")
def p07():
    bad = []
    for choice in ("alerts off", "account deleted"):
        with box() as b, quiet():
            b.user()
            uid, _ = alerts(b, FakeNotifier())
            assert b.svc.notify.security_alert({"kind": "banned", "address": ATTACKER}) == "queued"
            if choice == "alerts off":
                b.svc.notify.contacts.set(uid, Contact(phone=PHONE, enabled=False))
            else:
                b.svc.delete_user("Ana", "Ana")
            b.svc.notify.flush()
            if b.svc.status()["alerts"]["undelivered"]:
                bad.append(choice)
    assert not bad, f"/status says an attack alert was lost for 7 days after: {', '.join(bad)}"


@probe("P08", "High", "A task route lets the wrong agent change, delete or fill someone else's task")
def p08():
    with atk_bridge.hub() as h:
        a, b, c = (h.agent(i) for i in "abc")
        h.call("POST", "/v1/tasks", {"id": "own", "label": "O"})
        h.call("POST", "/v1/tasks", {"id": "ta", "label": "A", "created_by": "b"}, token=a)
        h.call("POST", "/v1/tasks/ta/members", {"agent_id": "b"}, token=a)
        h.call("POST", "/v1/tasks/own/members", {"agent_id": "b"})
        bad = []
        for token, m, p, body in ((b, "DELETE", "/v1/tasks/own", None), (b, "DELETE", "/v1/tasks/ta", None), (c, "DELETE", "/v1/tasks/ta", None),
                                  (c, "DELETE", "/v1/tasks/ta/", None), (c, "DELETE", "/v1/tasks/t%61", None),
                                  (c, "POST", "/v1/tasks/ta/members", {"agent_id": "c"}), (b, "POST", "/v1/tasks/ta/members", {"agent_id": "c"}),
                                  (b, "POST", "/v1/tasks/own/members", {"agent_id": "c"}), (c, "PATCH", "/v1/tasks/ta", {"status": "done"}),
                                  (c, "DELETE", "/v1/tasks/ta/members/b", None), (a, "DELETE", "/v1/tasks/own/members/b", None),
                                  (c, "POST", "/v1/tasks", {"id": "ta", "label": "mine"}), ("wrong", "DELETE", "/v1/tasks/ta", None)):
            status = h.call(m, p, body, token=token)[0]
            if status not in (401, 403, 404, 409):
                bad.append(f"{m} {p} {body}: {status}")
        if h.call("DELETE", "/v1/tasks/ta", token=a)[0] != 200 or h.call("GET", "/v1/tasks/ta")[0] != 404:
            bad.append("the maker cannot delete its own task")
        h.call("POST", "/v1/tasks", {"id": "ta", "label": "again"}, token=c)
        if h.call("GET", "/v1/tasks/ta")[1].get("member_count") != 0:
            bad.append("a new task with an old name takes over the old members")
        assert not bad, "; ".join(bad)


@probe("P09", "Low", "An agent makes the owner's 'stop' vanish unread by deleting the task it was sent to")
def p09():
    with atk_bridge.hub() as h:
        a, b, boss = h.agent("a"), h.agent("b"), h.agent("boss")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"}, token=a)
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"}, token=a)
        assert h.call("POST", "/v1/messages", {"to_task": "t", "body": "stop"}, token=boss)[0] == 201, "setup"
        h.call("DELETE", "/v1/tasks/t", token=a)
        seen = [m["body"] for m in h.call("GET", "/v1/agents/b/inbox", token=b)[1]["messages"]]
        assert "stop" in seen, "b never sees 'stop', and no trace of it is left"


@probe("P10", "Medium", "Deleting tasks while others write to them gives errors or leaves loose ends")
def p10():
    with atk_bridge.hub() as h:
        tokens, codes = [h.agent(i) for i in "abcd"], []

        def work(token, who):
            for i in range(25):
                codes.append(h.call("POST", "/v1/tasks", {"id": "x", "label": "x"}, token=token)[0])
                codes.append(h.call("POST", "/v1/tasks/x/members", {"agent_id": who}, token=token)[0])
                codes.append(h.call("POST", "/v1/messages", {"to_task": "x", "body": "hi"}, token=token)[0])
                codes.append(h.call("DELETE", "/v1/tasks/x", token=token)[0])
        threads = [threading.Thread(target=work, args=(t, w)) for t, w in zip(tokens, "abcd")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        h.call("DELETE", "/v1/tasks/x")
        loose = h.bridge._db.execute("SELECT (SELECT COUNT(*) FROM members) + (SELECT COUNT(*) FROM messages WHERE to_task IS NOT NULL)").fetchone()[0]
        assert len(codes) == 400 and max(codes) < 500 and not loose, f"{sorted(set(codes))}, {loose} loose rows"


@probe("P11", "Low", "The bridge starts with a family token that is easy to guess")
def p11():
    env = {**os.environ, "PYTHONPATH": str(ROOT / "bridge")}
    for token in ("", "x" * 16, "x" * 31, " " * 40):
        with folder() as tmp:
            try:
                got = subprocess.run([sys.executable, "-m", "mahiki_bridge", "serve", "--port", "0", "--db", str(tmp / "b.db")],
                                     env={**env, "MAHIKI_BRIDGE_TOKEN": token}, capture_output=True, timeout=3).returncode
            except subprocess.TimeoutExpired:
                got = "started"
            assert got == 2, f"token of {len(token)} characters ({token[:1]!r} repeated): {got}"
