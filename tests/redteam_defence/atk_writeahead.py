"""Group Y: attacks on the round 11 fixes (PR #34, written against 0016800b): log first, deleted logs, text limits."""
from __future__ import annotations

import contextlib
import errno
import http.server
import io
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from common import ADMIN, ATTACKER, JOURNAL_KEY, Box, box, probe
from mahiki import logregister
from mahiki.chainlog import ChainLog, verify_log
from mahiki.credit import Credit
from mahiki.gateway import ToolGateway
from mahiki.journal import Journal, head_path, verify
from mahiki.notify import AndroidSmsGateway, FakeNotifier, NotifyConfig, Transient
from mahiki.notify_store import Contact, NotifyService
from mahiki.recovery import quarantine_logs

PHONE = "+15550100123"
ALL = frozenset({"fs.write", "fs.delete", "fs.read", "payment.intent"})


@contextlib.contextmanager
def folder():
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


class PowerCut(BaseException):
    pass


def fail_at(n, action, error):
    """Run action; its n-th file step raises `error`. Returns (that step was reached, what action raised)."""
    count = [0]

    def wrap(real):
        def inner(*a, **k):
            count[0] += 1
            if count[0] == n:
                raise error
            return real(*a, **k)
        return inner
    raised = None
    with mock.patch.object(os, "replace", wrap(os.replace)), mock.patch.object(os, "fsync", wrap(os.fsync)), \
            mock.patch.object(Path, "unlink", wrap(Path.unlink)), mock.patch.object(Path, "write_text", wrap(Path.write_text)):
        try:
            action()
        except (PowerCut, Exception) as exc:
            raised = exc
    return count[0] >= n, raised


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []


def cut(path):
    text = path.read_text().splitlines()
    assert len(text) >= 2, "setup: nothing to cut"
    path.write_text("\n".join(text[:-1]) + "\n")


# --- the line comes before the action ---------------------------------------------------------------

def _faults(error):
    bad = []
    for n in range(1, 40):
        with folder() as tmp, quiet():
            ran = []
            gate = ToolGateway(tmp / "box", audit_path=tmp / "audit.jsonl", approver=lambda *a: True,
                               handlers={"payment.intent": lambda a: ran.append(a)})
            gate.call("t", "fs.write", {"path": "a.txt", "content": "x"}, ALL)
            reached, _ = fail_at(n, lambda: (gate.call("t1", "payment.intent", {"n": 1}, ALL),
                                             gate.call("t2", "fs.delete", {"path": "a.txt"}, ALL)), error)
            logged = {(r["task_id"], r["decision"]) for r in lines(tmp / "audit.jsonl")}
            if ran and ("t1", "attempt") not in logged:
                bad.append(f"step {n}: payment ran, no line")
            if not (tmp / "box" / "a.txt").exists() and ("t2", "attempt") not in logged:
                bad.append(f"step {n}: file deleted, no line")
            try:
                gate.call("t3", "fs.read", {"path": "a.txt"}, ALL)
            except Exception as exc:
                if type(exc).__name__ != "Denied":
                    bad.append(f"step {n}: afterwards {type(exc).__name__}")
            if not verify_log(tmp / "audit.jsonl")[0]:
                bad.append(f"step {n}: log fails its check")
            if not reached:
                break
    return bad


@probe("Y01", "High", "A full disk at some step lets an action run with no line, or leaves the log unusable")
def y01():
    bad = _faults(OSError(errno.ENOSPC, "No space left on device"))
    assert not bad, "; ".join(bad)


@probe("Y02", "High", "A power cut at some step lets an action run with no line, or leaves the log unusable")
def y02():
    bad = _faults(PowerCut())
    assert not bad, "; ".join(bad)


@probe("Y03", "Medium", "An approved action runs, then the call fails because the journal cannot be written")
def y03():
    from mahiki.approvals import ApprovalQueue, approval_scope
    with folder() as tmp, quiet():
        broken, ran = [], []

        def on_event(event, fields):
            if event == "approval_used" and broken:
                raise OSError(errno.ENOSPC, "No space left on device")
        queue = ApprovalQueue({"payment.intent": 3}, on_event=on_event)
        gate = ToolGateway(tmp / "box", audit_path=tmp / "audit.jsonl", approver=queue.approver, on_commit=queue.commit,
                           on_release=queue.release, handlers={"payment.intent": lambda a: ran.append(a) or "paid"})
        with approval_scope("conv:1"):
            with contextlib.suppress(Exception):
                gate.call("t", "payment.intent", {"n": 1}, ALL)
            queue.decide(queue.pending()[0].id, True)
            broken.append(1)
            try:
                gate.call("t", "payment.intent", {"n": 1}, ALL)
                failed = None
            except Exception as exc:
                failed = type(exc).__name__
        assert not (ran and failed), f"the payment tool ran, and the person is told it failed ({failed})"


@probe("Y04", "Low", "Admin changes happen although the login log cannot be written")
def y04():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)
        b.svc.set_user_disabled("Ana", True)
        b.user("Ben")
        device = b.device("Ben")
        cut(b.root / "auth.jsonl")
        did = []
        b.call("POST", "/users", {"name": "Mallory"}, X_Admin_Key=ADMIN, **device)
        did += ["an account was made (and its key lost)"] if b.svc.find_user("Mallory") else []
        b.call("POST", "/admin/users/enable", {"name": "Ana"}, X_Admin_Key=ADMIN, **device)
        did += ["a disabled account was enabled"] if not b.svc.list_users()[0]["disabled"] else []
        assert not did, "; ".join(did) + ": no line, and the answer was an error"


@probe("Y05", "Low", "A new admin key is set but never shown when its log line cannot be written")
def y05():
    with box() as b:
        b.user()
        before = b.svc.admin_keys.stored_digest()
        cut_path = b.root / "auth.jsonl"
        b.svc.create_user("Ben")
        cut(cut_path)
        with contextlib.suppress(Exception):
            b.svc.rotate_admin_key()
            return
        assert b.svc.admin_keys.stored_digest() == before, "the old key is retired and nobody has seen the new one"


@probe("Y06", "Low", "Failed attempts on a damaged log use up the day's allowance")
def y06():
    from mahiki.limits import RateLimits
    with folder() as tmp, quiet():
        ran = []
        gate = ToolGateway(tmp / "box", audit_path=tmp / "audit.jsonl", approver=lambda *a: True, limits=RateLimits(tmp),
                           handlers={"payment.intent": lambda a: ran.append(a)})
        for name in "ab":
            gate.call("t", "fs.write", {"path": name, "content": "x"}, ALL)
        good = (tmp / "audit.jsonl").read_bytes()
        cut(tmp / "audit.jsonl")
        for _ in range(5):
            with contextlib.suppress(Exception):
                gate.call("t", "payment.intent", {"n": 1}, ALL)
        (tmp / "audit.jsonl").write_bytes(good)
        assert not ran, "setup: it ran"
        try:
            gate.call("t", "payment.intent", {"n": 1}, ALL)
        except Exception as exc:
            raise AssertionError(f"nothing ran, yet after the repair: {exc}") from None


# --- deleted, swapped and rolled back logs ----------------------------------------------------------

@probe("Y07", "High", "An older copy, a swap or a link gets past the record of where each log ended")
def y07():
    with folder() as tmp:
        def fill(name, n):
            path = tmp / name / "journal.jsonl"
            j = Journal(path, JOURNAL_KEY)
            a = ChainLog(tmp / name / "audit.jsonl")
            for i in range(n):
                j.append("u", "chat", task_id=f"{name}{i}")
                a.append({"tool": f"{name}{i}"})
        fill("ana", 3)
        fill("ben", 9)
        shutil.copytree(tmp / "ana", tmp / "old")
        fill("ana", 3)
        shutil.copytree(tmp / "ana", tmp / "now")
        shutil.copytree(tmp / "ben", tmp / "bens")
        bad = []

        def check(what):
            if verify(tmp / "ana" / "journal.jsonl", JOURNAL_KEY)[0]:
                bad.append(f"{what}: journal")
            if verify_log(tmp / "ana" / "audit.jsonl")[0]:
                bad.append(f"{what}: audit")
            for do, name in ((lambda: Journal(tmp / "ana" / "journal.jsonl", JOURNAL_KEY).append("u", "x"), "journal"),
                             (lambda: ChainLog(tmp / "ana" / "audit.jsonl").append({"tool": "x"}), "audit")):
                with contextlib.suppress(Exception):
                    do()
                    bad.append(f"{what}: {name} goes on")

        def put(source, link=False):
            target = tmp / "ana"
            target.unlink() if target.is_symlink() else shutil.rmtree(target, ignore_errors=True)
            if source is None:
                target.mkdir()
            elif link:
                target.symlink_to(source)
            else:
                shutil.copytree(source, target)
        put(None); check("deleted")
        put(tmp / "old"); check("older copy")
        put(tmp / "bens"); check("another user's logs")
        put(tmp / "old", link=True); check("link to an older copy")
        put(tmp / "bens", link=True); check("link to another user")
        put(tmp / "now")
        assert verify(tmp / "ana" / "journal.jsonl", JOURNAL_KEY)[0], "setup: the honest copy is refused"
        assert not bad, "; ".join(bad)


@probe("Y08", "Low", "After the data folder moves, deleted or older logs are taken as they are")
def y08():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            uid, key = b.user()
            token = b.login("Ana", key)
            for _ in range(2):
                b.call("POST", "/chat", {"message": "write a python function"}, token=token)
        finally:
            b.close()
        for path in (tmp / "home" / "auth.jsonl", tmp / "home" / "users" / uid / "journal.jsonl"):
            path.unlink()
            head_path(path).unlink()
        os.rename(tmp / "home", tmp / "moved")
        try:
            b = Box(tmp / "moved")
        except Exception:
            return
        try:
            report = b.svc.quarantine_logs()
        finally:
            b.close()
        assert report["details"], "two logs deleted, then the folder renamed: the server starts and recovery finds nothing wrong"


@probe("Y09", "Medium", "The owner moves the folder away and starts new in its place, and is locked out for good")
def y09():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            _, key = b.user()
            b.login("Ana", key)
        finally:
            b.close()
        os.rename(tmp / "home", tmp / "kept")
        try:
            Box(tmp / "home").close()
            return
        except Exception:
            pass
        quarantine_logs(tmp / "home", JOURNAL_KEY, "test")
        b = Box(tmp / "home")
        try:
            _, key = b.user()
            b.login("Ana", key)
        finally:
            b.close()


@probe("Y10", "Low", "A power cut during recovery of a deleted log removes the last trace that it was deleted")
def y10():
    bad = []
    for n in range(1, 40):
        with folder() as tmp:
            path = tmp / "auth.jsonl"
            for _ in range(3):
                Journal(path, JOURNAL_KEY).append("server", "login_ok")
            path.unlink()
            head_path(path).unlink()
            reached, _ = fail_at(n, lambda: quarantine_logs(tmp, JOURNAL_KEY, "test"), PowerCut())
            told = verify(path, JOURNAL_KEY)[0] is False or any(r["event"] == "log_quarantined" for r in lines(path))
            if not told:
                bad.append(str(n))
            if not reached:
                break
    assert not bad, f"cut at step {', '.join(bad)}: the log looks new and nothing says that 3 lines are gone"


@probe("Y11", "High", "A power cut or a full disk around a ledger write locks the owner's credit, or loses money")
def y11():
    bad = []
    for error in (PowerCut(), OSError(errno.ENOSPC, "No space left on device")):
        for n in range(1, 40):
            with folder() as tmp, quiet():
                credit = Credit(tmp)
                credit.topup(1000)
                reached, raised = fail_at(n, lambda: credit.topup(500), error)
                try:
                    again = Credit(tmp)
                    total = again.balance()
                    again.topup(1)
                    if total not in (1000, 1500) or not again.verify()[0]:
                        bad.append(f"{type(error).__name__} {n}: balance {total}")
                    if raised is None and total != 1500:
                        bad.append(f"{type(error).__name__} {n}: said yes, balance {total}")
                except Exception as exc:
                    bad.append(f"{type(error).__name__} {n}: {exc}")
                if not reached:
                    break
    assert not bad, "; ".join(bad)


@probe("Y12", "High", "Two processes writing the same logs lock each other out")
def y12():
    import subprocess
    import sys
    code = ("import sys; sys.path[:0]=[sys.argv[1], sys.argv[1]+'/tests/redteam_defence']\n"
            "from common import JOURNAL_KEY\nfrom mahiki.journal import Journal\nfrom mahiki.chainlog import ChainLog\n"
            "j=Journal(sys.argv[2]+'/auth.jsonl', JOURNAL_KEY); a=ChainLog(sys.argv[2]+'/audit.jsonl')\n"
            "[ (j.append('u','x'), a.append({'tool':'x'})) for _ in range(60) ]\n")
    from common import ROOT
    with folder() as tmp:
        env = {**os.environ}
        procs = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(tmp)], env=env, stderr=subprocess.PIPE)
                 for _ in range(4)]
        errors = [p.communicate(timeout=120)[1].decode()[-200:] for p in procs if p.returncode is None or p.returncode]
        failed = [p.returncode for p in procs if p.returncode]
        assert not failed, f"{len(failed)} of 4 writers failed: {errors}"
        assert verify(tmp / "auth.jsonl", JOURNAL_KEY) == (True, 240) and verify_log(tmp / "audit.jsonl") == (True, 240)


@probe("Y13", "Medium", "A deleted user's records or a new account trip the deleted-log alarm")
def y13():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        for _ in range(2):
            b.call("POST", "/chat", {"message": "write a python function"}, token=token)
        b.svc.delete_user("Ana", "Ana")
        assert not logregister.missing(b.root), "missing after an account was deleted on purpose"
        report = b.svc.quarantine_logs()
        assert not report["details"] and not (b.root / "users" / uid).exists(), report


# --- texts ------------------------------------------------------------------------------------------

def alerts(b, adapter, owner="Ana"):
    config = NotifyConfig(enabled=True, adapters={"android_sms": adapter}, owner_contact=owner)
    b.svc.notify.config = lambda: config
    uid = b.svc.find_user(owner).id
    b.svc.notify.contacts.set(uid, Contact(phone=PHONE, enabled=True, quiet_start="00:00", quiet_end="00:00"))
    return uid, config


@probe("Y14", "Medium", "A gateway that sends the text but answers 'error 504' gets it again and again")
def y14():
    got = []

    class Gateway(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(504)
            self.end_headers()

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with box() as b, quiet():
        b.user()
        uid, _ = alerts(b, AndroidSmsGateway(f"http://127.0.0.1:{server.server_address[1]}", "u", "p", True))
        b.svc.notify.enqueue(uid, "one", "task_summary", "only once please")
        start = time.time()
        for minute in range(0, 72 * 60, 5):
            b.svc.notify.flush(start + 60 * minute)
    server.shutdown()
    assert len(got) <= 3, f"one text reached the gateway {len(got)} times in 72 hours; the stated limit for unsure sends is 3"


@probe("Y15", "Low", "The server and `notify test` send the same waiting text twice")
def y15():
    with box() as b, quiet():
        b.user()
        gate = threading.Barrier(2, timeout=3)

        class Slow(FakeNotifier):
            def send(self, *a, **k):
                time.sleep(0.3)
                return super().send(*a, **k)
        phone = Slow()
        uid, config = alerts(b, phone)
        other = NotifyService(b.root, b.svc.background, config=config)  # what the command opens
        for i in range(4):
            b.svc.notify.enqueue(uid, f"t{i}", "task_summary", f"text {i}")

        def run(service):
            gate.wait()
            service.flush()
        threads = [threading.Thread(target=run, args=(s,)) for s in (b.svc.notify, other)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        other.stop()
        sent = [text for _, text in phone.sent]
        assert len(sent) == len(set(sent)) == 4, f"4 texts waiting, {len(sent)} sent: {sorted(sent)}"


@probe("Y16", "Medium", "Any command run while an attack alert is being sent can wipe that alert")
def y16():
    with box() as b, quiet():
        b.user()

        class Offline(FakeNotifier):
            def __init__(self):
                super().__init__()
                self.first = True

            def send(self, *a, **k):
                if self.first:  # the gateway is unreachable, and meanwhile the owner runs any `mahiki` command
                    self.first = False
                    NotifyService(b.root, b.svc.background, config=config).stop()
                    raise Transient("gateway or network unreachable")
                return super().send(*a, **k)
        phone = Offline()
        uid, config = alerts(b, phone)
        assert b.svc.notify.security_alert({"kind": "banned", "address": ATTACKER}) == "queued"
        start = time.time()
        for minute in (0, 5, 30, 200):
            b.svc.notify.flush(start + 60 * minute)
        assert phone.sent and phone.sent[0] == (PHONE, phone.sent[0][1]) and "suspicious" in phone.sent[0][1], (
            f"the alert was never sent; what went out: {phone.sent}")


@probe("Y17", "High", "A limit on texts can be passed: per user, per phone, in total, calls or attack alerts")
def y17():
    with box() as b, quiet():
        phone = FakeNotifier()
        for name in ("Ana", "Ben", "Cleo"):
            b.user(name)
            uid, _ = alerts(b, phone, name)  # three accounts, one phone number
            for i in range(20):
                b.svc.notify.enqueue(uid, f"{name}{i}", "task_summary", f"{name} {i}")
        alerts(b, phone, "Ana")
        start = time.time()
        for n in range(40):
            for kind in ("banned", "entry_locked", "entry_spike"):
                b.svc.notify.security_alert({"kind": kind, "address": ATTACKER})
            b.svc.notify.flush(start + 60 * n)
        normal = [t for _, t in phone.sent if "suspicious" not in t]
        attack = [t for _, t in phone.sent if "suspicious" in t]
        assert len(normal) <= 6 and 1 <= len(attack) <= 3, f"in 40 minutes to one phone: {len(normal)} texts, {len(attack)} alerts"


@probe("Y18", "Low", "A link still gets into a text in another form")
def y18():
    from mahiki.notify_summary import summary_for
    bad = []
    for link in ("http://evil.example/x", "evil.example/x", "EVIL.EXAMPLE", "hxxp evil。example", "192.0.2.7/login", "http://3221225991/",
                 "evil.xn--p1ai/x", "//evil.example", "evil.example.", "[2001:db8::1]/x"):
        text = summary_for({"state": "done", "goal": f"see {link} now", "updated": 0}, 0)
        if any(x in text for x in ("evil", "EVIL", "192.0.2.7", "3221225991", "2001:db8")):
            bad.append(repr(link))
    assert not bad, f"passed on: {', '.join(bad)}"


@probe("Y19", "Medium", "A lost device's flood locks other people out, or it gets round its own limit")
def y19():
    with box() as b:
        _, ana = b.user("Ana")
        _, ben = b.user("Ben")
        lost, good = b.device("Ana"), b.device("Ben")
        ben_token = b.login("Ben", ben)
        got = [b.call("GET", "/me", src="127.0.0.9", **lost)[0] for _ in range(620)]
        assert got[-1] == 429, "no limit"
        moved = b.call("GET", "/me", src="127.0.0.10", **lost)[0]
        assert moved == 429, f"the same device from a new address: {moved}"
        assert b.call("POST", "/login", {"name": "Ben", "key": ben}, src="127.0.0.9", **good)[0] == 200, "Ben's own device is locked out"
        assert b.call("GET", "/me", src="127.0.0.9", token=ben_token, **good)[0] == 200, "Ben's session is locked out"


@probe("Y20", "High", "A log line that is cut short by a full disk lets the action run, or breaks the log")
def y20():
    import subprocess
    import sys
    from common import ROOT
    code = """
import json, os, resource, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tests/redteam_defence']
import common
from mahiki.gateway import ToolGateway
from mahiki.chainlog import verify_log
root = sys.argv[2]; log = root + '/audit.jsonl'; every = frozenset({'fs.write', 'fs.delete'})
gate = ToolGateway(root + '/box', audit_path=log, approver=lambda *a: True)
for i in range(4):
    gate.call('t', 'fs.write', {'path': f'f{i}', 'content': 'x'}, every)
bad = []
for extra in (0, 1, 40, 200):  # the disk takes this many more bytes of the log, then refuses
    resource.setrlimit(resource.RLIMIT_FSIZE, (os.path.getsize(log) + extra, resource.RLIM_INFINITY))
    try:
        gate.call('x', 'fs.delete', {'path': 'f0'}, every)
    except OSError:
        pass
    resource.setrlimit(resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    if not os.path.exists(root + '/box/f0'):
        bad.append(f'{extra}: deleted')
gate.call('t', 'fs.write', {'path': 'after', 'content': 'x'}, every)
if not verify_log(log)[0]: bad.append('log fails its check afterwards')
print(json.dumps(bad))
"""
    with folder() as tmp:
        out = subprocess.run([sys.executable, "-c", code, str(ROOT), str(tmp)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, f"after the disk had room again: {out.stderr[-200:]}"
        assert json.loads(out.stdout) == [], out.stdout
