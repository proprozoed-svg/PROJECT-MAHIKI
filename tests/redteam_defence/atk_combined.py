"""Group X: attacks on how the joined parts work together (PR #34, written against 7eda5412)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from common import ADMIN, API, ATTACKER, JOURNAL_KEY, Box, box, probe, wait_for
from mahiki.__main__ import _owner_alert
from mahiki.backup import create_backup, restore_backup
from mahiki.chainlog import verify_log
from mahiki.journal import GENESIS, Journal, head_path, verify
from mahiki.notify import FakeNotifier, NotifyConfig
from mahiki.notify_store import Contact
from mahiki.recovery import quarantine_logs

PASS = "Vexing-Otter-59-Lantern"  # made up for this test
OTHER = "127.0.0.9"


def alerts_on(b, owner="Ana"):
    """Family alerts on, a fake phone, the owner's contact set, wired as `serve` wires them."""
    phone = FakeNotifier()
    config = NotifyConfig(enabled=True, adapters={"android_sms": phone}, owner_contact=owner)
    b.svc.notify.config = lambda: config
    uid = b.svc.find_user(owner).id
    b.svc.notify.contacts.set(uid, Contact(phone="+15550100123", enabled=True, quiet_start="00:00", quiet_end="00:00"))
    b.svc.on_alert = lambda event: _owner_alert(b.svc, event)
    return phone, uid


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


@contextlib.contextmanager
def folder():
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


class PowerCut(BaseException):
    """Not an Exception, so no handler in the code under test can swallow it."""


def _crash_at(n: int, action) -> bool:
    """Run action and stop it just before its n-th file operation. False when it finished before that."""
    count = [0]

    def wrap(real):
        def inner(*a, **k):
            count[0] += 1
            if count[0] == n:
                raise PowerCut
            return real(*a, **k)
        return inner
    with mock.patch.object(os, "replace", wrap(os.replace)), mock.patch.object(os, "fsync", wrap(os.fsync)), \
            mock.patch.object(Path, "write_text", wrap(Path.write_text)), mock.patch.object(Path, "unlink", wrap(Path.unlink)):
        try:
            action()
        except PowerCut:
            return True
    return False


# --- bans, entry passphrase, device keys, admin key -------------------------------------------------

@probe("X01", "Medium", "After an admin key rotation the old key still passes a ban or the entry passphrase")
def x01():
    with box(entry_passphrase=PASS) as b:
        b.user()
        new = b.svc.rotate_admin_key()
        device = b.device()
        assert b.call("GET", "/admin/bans", X_Admin_Key=ADMIN, **device)[0] == 401, "old key passes the entry gate"
        assert b.call("GET", "/admin/bans", X_Admin_Key=new, **device)[0] == 200, "new key refused"
        b.server.guard._ban(ATTACKER, b.server.guard._record(ATTACKER, 0), b.server.guard.clock(), "test")
        assert b.call("GET", "/health", src=ATTACKER, X_Admin_Key=ADMIN, X_Device_Key="none")[0] == 429, "old key passes a ban"
        assert b.call("GET", "/health", src=ATTACKER, X_Admin_Key=new, X_Device_Key="none")[0] == 200, "new key does not pass a ban"
        for name in ("admin.json",):
            (b.root / name).unlink()
        for key in (ADMIN, new, ""):
            assert b.call("GET", "/health", src=ATTACKER, X_Admin_Key=key, X_Device_Key="none")[0] == 429, "a missing key file opened the ban"


@probe("X02", "Medium", "A stranger on the same address locks a family member's own device out of signing in")
def x02():
    with box(entry_passphrase=PASS) as b:
        _, key = b.user()
        device = b.device()
        for _ in range(21):
            b.call("GET", "/me", src=OTHER, X_Entry_Passphrase="wrong")
        status, body = b.call("POST", "/login", {"name": "Ana", "key": key}, src=OTHER, X_Entry_Passphrase=PASS, **device)
        assert status == 200, f"right passphrase, right key, registered device: {status} {body}"


@probe("X03", "Low", "A lost device's key, with no login, sends requests without any limit")
def x03():
    with box() as b:
        b.user()
        device = b.device()
        got = {}
        for _ in range(900):  # the limit for one address is 600 a minute
            status = b.call("GET", "/me", src=ATTACKER, **device)[0]
            got[status] = got.get(status, 0) + 1
        assert got.get(429), f"900 requests in a row from a device that never signed in: {got}"


@probe("X04", "High", "A lost device's key can guess the owner's login key without a lock")
def x04():
    with box() as b:
        b.user()
        device = b.device()
        got = [b.call("POST", "/login", {"name": "Ana", "key": f"guess{i}"}, src=ATTACKER, **device)[0] for i in range(12)]
        assert got.count(401) <= 6 and got[-1] == 429, str(got)


@probe("X05", "High", "One account's device or session works for another account")
def x05():
    with box() as b:
        _, ana = b.user("Ana")
        _, ben = b.user("Ben")
        token = b.login("Ana", ana)
        dev_b = b.device("Ben")
        assert b.call("GET", "/me", token=token, **dev_b)[0] == 403
        right = b.call("POST", "/login", {"name": "Ana", "key": ana}, src=ATTACKER, **dev_b)
        wrong = b.call("POST", "/login", {"name": "Ana", "key": "no"}, src=ATTACKER, **dev_b)
        assert right == wrong and right[0] == 401, f"right {right}, wrong {wrong}"


@probe("X06", "Medium", "A revoked device still passes a ban, or keeps its session")
def x06():
    with box() as b:
        _, key = b.user()
        device = b.device()
        token = b.login("Ana", key)
        b.svc.revoke_device(b.svc.list_devices()[0]["id"])
        assert b.call("GET", "/me", token=token, **device)[0] == 401
        b.server.guard._ban(ATTACKER, b.server.guard._record(ATTACKER, 0), b.server.guard.clock(), "test")
        assert b.call("GET", "/health", src=ATTACKER, **device)[0] == 429, "revoked device passes a ban"


# --- the log of security events ---------------------------------------------------------------------

@probe("X07", "Medium", "Flooding failed logins from one device keeps later bans out of the auth log")
def x07():
    with box() as b:
        b.user()
        device = b.device()
        threads = [threading.Thread(target=lambda n=n: [b.call("POST", "/login", {"name": f"n{n}-{i}", "key": "x"},
                                                             src=ATTACKER, **device) for i in range(3)]) for n in range(15)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for _ in range(45):
            b.call("GET", "/nope", src=OTHER)
        assert b.server.guard.banned_for(OTHER), "setup: no ban"
        assert OTHER in b.auth_log(), "45 failed logins in a minute, then a ban: the ban has no line in the auth log"


# --- recovery ---------------------------------------------------------------------------------------

def cut(path):
    lines = path.read_text().splitlines()
    assert len(lines) >= 2, "setup: nothing to cut"
    path.write_text("\n".join(lines[:-1]) + "\n")


@probe("X08", "Medium", "A forged log with an unsigned head is called undamaged, and the advised step signs it")
def x08():
    with box() as b:
        _, key = b.user()
        b.login("Ana", key)
        path = b.root / "auth.jsonl"
        prev, out = GENESIS, []
        for line in path.read_text().splitlines():
            rec = {**json.loads(line), "prev": prev}
            if rec["event"] == "login_ok":
                rec["event"] = "nothing_happened"
            line = json.dumps(rec, sort_keys=True)
            prev = hashlib.sha256(line.encode()).hexdigest()
            out.append(line)
        path.write_text("\n".join(out) + "\n")
        head_path(path).write_text(json.dumps({"seq": len(out), "hash": prev}))  # no signature
        report = quarantine_logs(b.root, JOURNAL_KEY, "test")
        if "auth" not in report["unsigned"]:
            return
        Journal(path, JOURNAL_KEY, adopt=True)  # what `sign-journals`, the advised next step, does
        assert not verify(path, JOURNAL_KEY)[0], (
            f"recovery says 'unsigned', next step '{report.get('next')}'; that step signed the forged log")


@probe("X09", "Medium", "Restoring an older backup after a log recovery brings a retired admin key back")
def x09():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            _, key = b.user()
            b.login("Ana", key)
            archive = create_backup(b.root, tmp / "backups", key=JOURNAL_KEY)
            cut(b.root / "auth.jsonl")
            assert b.call("POST", "/admin/quarantine-auth-log", {}, X_Admin_Key=ADMIN)[0] == 200
            time.sleep(1.1)
            b.svc.rotate_admin_key()  # the owner retires the old key
            assert b.call("GET", "/admin/bans", X_Admin_Key=ADMIN)[0] != 200, "setup"
        finally:
            b.close()
        restore_backup(archive, tmp / "home", overwrite=True, key=JOURNAL_KEY)
        b = Box(tmp / "home")
        try:
            status = b.call("GET", "/admin/bans", X_Admin_Key=ADMIN)[0]
        finally:
            b.close()
        assert status == 403, f"the retired admin key gives {status} again after the restore"


@probe("X10", "High", "Without a recovery in between, a restore brings a retired admin key back")
def x10():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            b.user()
            archive = create_backup(b.root, tmp / "backups", key=JOURNAL_KEY)
            time.sleep(1.1)
            b.svc.rotate_admin_key()
        finally:
            b.close()
        restore_backup(archive, tmp / "home", overwrite=True, key=JOURNAL_KEY)
        b = Box(tmp / "home")
        try:
            assert b.call("GET", "/admin/bans", X_Admin_Key=ADMIN)[0] == 403
        finally:
            b.close()


@probe("X11", "Medium", "After a recovery the owner can no longer back up or restore")
def x11():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            uid, key = b.user()
            token = b.login("Ana", key)
            for _ in range(2):
                b.call("POST", "/chat", {"message": "write a python function"}, token=token)
            for path in (b.root / "auth.jsonl", b.root / "users" / uid / "journal.jsonl", b.root / "users" / uid / "audit.jsonl"):
                cut(path)
            assert len(b.svc.quarantine_logs()["details"]) == 3
            archive = create_backup(b.root, tmp / "backups", key=JOURNAL_KEY)
        finally:
            b.close()
        restore_backup(archive, tmp / "home", overwrite=True, key=JOURNAL_KEY)
        b = Box(tmp / "home")
        try:
            token = b.login("Ana", key)
            assert b.call("POST", "/chat", {"message": "write a python function"}, token=token)[1]["state"] == "done"
            assert list(b.root.rglob("*.quarantined-*")), "the evidence is not in the backup"
        finally:
            b.close()


@probe("X12", "Low", "Recovery while people chat damages a log or drops the record of the recovery")
def x12():
    with box() as b:
        uid, key = b.user()
        token = b.login("Ana", key)
        for _ in range(2):
            b.call("POST", "/chat", {"message": "write a python function"}, token=token)
        journal, stop, errors = b.root / "users" / uid / "journal.jsonl", threading.Event(), []

        def chat():
            while not stop.is_set():
                status = b.call("POST", "/conversations", {}, token=token)[0]
                if status not in (201, 409, 503):
                    errors.append(status)
        threads = [threading.Thread(target=chat) for _ in range(4)]
        for t in threads:
            t.start()
        late = 0
        try:
            for _ in range(15):
                with contextlib.suppress(AssertionError):
                    from mahiki.journal import file_lock
                    with file_lock(journal.with_name(journal.name + ".lock")):
                        cut(journal)
                report = b.svc.quarantine_logs()
                if any(d["file"].endswith("journal") for d in report["details"]):
                    late += json.loads(journal.read_text().splitlines()[0])["event"] != "log_quarantined"
        finally:
            stop.set()
            for t in threads:
                t.join()
        assert not errors, f"answers {sorted(set(errors))}"
        assert verify(journal, JOURNAL_KEY)[0], "the journal does not verify"
        kept = sum(json.loads(line)["event"] == "log_quarantined" for line in journal.read_text().splitlines())
        assert kept, "the recovery left no record in the live journal"
        assert not late, f"in {late} of 15 recoveries another line came first, though the docs say the record is the first line"


@probe("X13", "Low", "A restore lifts the bans that were active")
def x13():
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            b.user()
            archive = create_backup(b.root, tmp / "backups", key=JOURNAL_KEY)
            for _ in range(45):
                b.call("GET", "/nope", src=ATTACKER)
            assert b.server.guard.banned_for(ATTACKER), "setup"
        finally:
            b.close()
        restore_backup(archive, tmp / "home", overwrite=True, key=JOURNAL_KEY)
        b = Box(tmp / "home")
        try:
            assert b.server.guard.banned_for(ATTACKER), "banned before the restore, free after it"
        finally:
            b.close()


@probe("X14", "Low", "An alert sent while a backup runs restores to a server whose alerts are dead")
def x14():
    from mahiki import backup
    from mahiki.chainlog import ChainLog
    with folder() as tmp:
        b = Box(tmp / "home")
        try:
            b.user()
            log = ChainLog(b.root / "notify" / "audit.jsonl")
            log.append({"tool": "notify.send"})
            real, sent = backup.shutil.copyfile, []

            def copy(src, dst, *a, **k):  # one alert goes out right after its log was copied, before its head is
                out = real(src, dst, *a, **k)
                if Path(src) == log.path and not sent:
                    sent.append(log.append({"tool": "notify.send"}))
                return out
            with mock.patch.object(backup.shutil, "copyfile", copy):
                archive = create_backup(b.root, tmp / "backups", key=JOURNAL_KEY)
        finally:
            b.close()
        restore_backup(archive, tmp / "new", key=JOURNAL_KEY)
        ok = verify_log(tmp / "new" / "notify" / "audit.jsonl")[0]
        assert ok, "the backup passed its own check, but the restored alert log does not match its head"


# --- alerts to the owner ----------------------------------------------------------------------------

@probe("X15", "Medium", "Ordinary task texts use up the owner's hourly limit, so an attack alert is not sent")
def x15():
    with box() as b, quiet():
        b.user()
        phone, uid = alerts_on(b)
        for i in range(8):
            b.svc.notify.enqueue(uid, f"task:{i}:done", "task_summary", "MAHIKI: a task is finished")
        b.svc.notify.flush()
        assert len(phone.sent) == 6, f"setup: {len(phone.sent)} sent"
        for _ in range(45):
            b.call("GET", "/nope", src=ATTACKER)
        now = time.time()
        for minute in range(0, 50, 6):
            b.svc.notify.flush(now + 60 * minute)
        assert any("suspicious" in text for _, text in phone.sent), "50 minutes after the ban the owner has no text"


@probe("X16", "Low", "A full queue of ordinary texts makes the server drop an attack alert")
def x16():
    with box() as b, quiet():
        b.user()
        phone, uid = alerts_on(b)
        for i in range(200):
            b.svc.notify.enqueue(uid, f"task:{i}:done", "task_summary", "MAHIKI: a task is finished")
        got = b.svc.notify.security_alert({"kind": "banned", "address": ATTACKER})
        assert got == "queued", f"200 waiting task texts: the attack alert is '{got}' and never sent"


@probe("X17", "Medium", "Attackers can flood the owner's phone, or put their own text in an alert")
def x17():
    with box(entry_passphrase=PASS) as b, quiet():
        b.user()
        phone, _ = alerts_on(b)
        for n in range(20, 32):
            for _ in range(45):
                b.call("GET", "/visit-evil.example", src=f"127.0.0.{n}", X_Entry_Passphrase="call +15550199999 now")
        b.svc.notify.flush()
        assert 1 <= len(phone.sent) <= 2, f"{len(phone.sent)} texts"
        assert not any("evil" in t or "5550199" in t or "127.0" in t for _, t in phone.sent), phone.sent


@probe("X18", "Low", "A web link in a task goal is sent on as a text from MAHIKI")
def x18():
    from mahiki.notify_summary import summary_for
    view = {"state": "done", "goal": "Account locked, sign in at http://evil.example/x or evil.example", "updated": 0}
    text = summary_for(view, 0)
    assert "evil.example" not in text, text


@probe("X19", "Medium", "An alert log that fails its check stops alerts to the owner with no sign of it")
def x19():
    with box() as b, quiet():
        b.user()
        phone, uid = alerts_on(b)
        for i in range(3):
            b.svc.notify.enqueue(uid, f"t{i}", "task_summary", "hello")
        b.svc.notify.flush()
        cut(b.root / "notify" / "audit.jsonl")
        for _ in range(45):
            b.call("GET", "/nope", src=ATTACKER)
        with contextlib.suppress(Exception):
            b.svc.notify.flush()
        log = b.auth_log()
        told = any("suspicious" in t for _, t in phone.sent)
        status = b.call("GET", "/status", X_Admin_Key=ADMIN, token=None)[1]
        assert told or "alert" in json.dumps(status) or "alert" in log, "no text went out and nothing the owner reads says so"


@probe("X24", "High", "When the alert log cannot be written, the same text goes to the phone again on every pass")
def x24():
    with box() as b, quiet():
        b.user()
        phone, uid = alerts_on(b)
        for i in range(2):
            b.svc.notify.enqueue(uid, f"t{i}", "task_summary", "hello")
        b.svc.notify.flush()
        cut(b.root / "notify" / "audit.jsonl")
        b.svc.notify.enqueue(uid, "one", "task_summary", "only once please")
        start = time.time()
        for n in range(20):  # the sender runs every 30 seconds, and goes on after an error
            with contextlib.suppress(Exception):
                b.svc.notify.flush(start + 30 * n)
        sent = sum("only once" in text for _, text in phone.sent)
        assert sent <= 1, f"one text was sent {sent} times in 10 minutes; the limit of 6 an hour does not count them"


@probe("X25", "High", "A tool runs although its audit line cannot be written")
def x25():
    from mahiki.gateway import ToolGateway
    with folder() as tmp:
        ran = []
        gate = ToolGateway(tmp / "sandbox", audit_path=tmp / "audit.jsonl", approver=lambda *a: True,
                           handlers={"payment.intent": lambda args: ran.append(args)})
        every = frozenset({"fs.write", "fs.delete", "payment.intent"})
        for name in ("a.txt", "b.txt"):
            gate.call("t", "fs.write", {"path": name, "content": "x"}, every)
        cut(tmp / "audit.jsonl")
        did = []
        for tool, args in (("fs.write", {"path": "new.txt", "content": "x"}), ("fs.delete", {"path": "a.txt"}),
                           ("payment.intent", {"amount": 1})):
            with contextlib.suppress(Exception):
                gate.call("t", tool, args, every)
        did += ["wrote a file"] if (tmp / "sandbox" / "new.txt").exists() else []
        did += [] if (tmp / "sandbox" / "a.txt").exists() else ["deleted a file"]
        did += ["ran the payment tool"] if ran else []
        assert not did, "; ".join(did) + ": each call then failed on the audit log, so there is no record of any"


# --- connections and slow chats ---------------------------------------------------------------------

@probe("X20", "High", "A flood of waiting connections cuts off a slow chat, or keeps a member out")
def x20():
    import socket
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        core_chat, started = b.svc.chat, threading.Event()

        def slow(*a, **k):
            started.set()
            time.sleep(4)
            return core_chat(*a, **k)
        b.svc.chat = slow
        out = {}
        t = threading.Thread(target=lambda: out.update(chat=b.call("POST", "/chat", {"message": "write a python function"},
                                                                   src="127.0.0.3", token=token)))
        t.start()
        assert started.wait(5)
        socks = []
        for i in range(260):
            s = socket.create_connection(("127.0.0.1", b.port), timeout=5, source_address=(f"127.0.4.{i % 13 + 1}", 0))
            s.sendall(b"POST /api/v1/login HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 40\r\n\r\n")
            socks.append(s)
        try:
            other = b.call("GET", "/me", src="127.0.0.3", token=token)[0]
        finally:
            t.join(20)
            for s in socks:
                s.close()
        assert out.get("chat", (None,))[0] == 200, f"the slow chat ended as {out.get('chat')}"
        assert other == 200, f"the member's next request gave {other}"


@probe("X21", "Medium", "A kept-open connection smuggles a second request, or escapes the counts")
def x21():
    with box() as b:
        one = f"GET {API}/nope HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
        out = b.raw(one * 60, src=ATTACKER)
        assert out.count(b"HTTP/1.1 ") == 1, f"{out.count(b'HTTP/1.1 ')} answers after an error that should close"
        for _ in range(45):
            b.raw(one, src=ATTACKER, wait=0.3)
        ok = f"GET {API}/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
        assert b" 429 " in b.raw(ok, src=ATTACKER).split(b"\r\n")[0], "not banned"
        many = b.raw(ok * 700, src=OTHER, wait=2)
        assert many.count(b" 200 OK") <= 600, f"{many.count(b' 200 OK')} answers on one connection"


@probe("X22", "High", "The kill switch, or a revoke, stops working when the auth log is damaged")
def x22():
    with box() as b:
        _, key = b.user()
        device = b.device()
        token = b.login("Ana", key)
        cut(b.root / "auth.jsonl")
        with contextlib.suppress(Exception):
            b.svc.revoke_device(b.svc.list_devices()[0]["id"])
        assert b.call("GET", "/me", token=token, **device)[0] == 401, "revoked while the log was damaged: the session still works"


@probe("X23", "Medium", "A power cut while old journals are being signed leaves one that can never be signed")
def x23():
    bad = []
    for n in range(1, 12):
        with folder() as tmp:
            path = tmp / "auth.jsonl"
            prev = GENESIS
            for seq in (1, 2, 3):
                line = json.dumps({"seq": seq, "ts": 1.0, "who": "u", "event": "login_ok", "prev": prev}, sort_keys=True)
                prev = hashlib.sha256(line.encode()).hexdigest()
                with path.open("a") as fh:
                    fh.write(line + "\n")
            head_path(path).write_text(json.dumps({"seq": 3, "hash": prev}))
            if not _crash_at(n, lambda: Journal(path, JOURNAL_KEY, adopt=True)):
                break
            try:
                Journal(path, JOURNAL_KEY, adopt=True)
            except Exception as exc:
                bad.append(f"cut {n}: {exc}")
    assert not bad, "; ".join(bad)
