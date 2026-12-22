"""Group O: attacks on the round 14 fixes, and many users at once (PR #34, written against 317f3f5d)."""
from __future__ import annotations

import collections
import errno
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import atk_bridge
from atk_writeahead import cut, folder, quiet
from common import ATTACKER, JOURNAL_KEY, PROBES, ROOT, box, probe
from mahiki.admin_key import ADMIN_FILE, ROTATED_MARK, AdminKeys
from mahiki.chainlog import verify_log
from mahiki.devices import MAX_DEVICES_CEILING
from mahiki.journal import verify

PROBES.clear()  # the files imported for their helpers run as groups of their own
RUN_S = float(os.environ.get("RT_LOAD_S", "8"))
TASK = {"goal": "later", "grants": ["fs.write"], "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}]}


def cli(b, *args, typed="", tries=8):
    """One real `mahiki` command in its own process, on the same data folder. A command that crashes on start because a
    file went away is run again: that fault has its own attack (O10)."""
    for _ in range(tries - 1):
        code, out = cli(b, *args, typed=typed, tries=1)
        if "FileNotFoundError" not in out:
            return code, out
    done = subprocess.run([sys.executable, "-m", "mahiki", *args], cwd=ROOT, input=typed, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "MAHIKI_HOME": str(b.root), "PYTHONPATH": str(ROOT)})
    return done.returncode, done.stdout + done.stderr


class Load:
    """A running server with steady users, whose sessions must never break, and room to add trouble."""

    def __init__(self, b, steady=5):
        self.b, self.stop, self.bad, self.count, self.threads = b, threading.Event(), [], collections.Counter(), []
        b.svc.set_device_limit(MAX_DEVICES_CEILING)
        self.steady = []
        for i in range(steady):
            name = f"Steady{i}"
            uid, key = b.user(name)
            device = {"X_Device_Key": b.svc.add_device(name, "phone")["key"]}
            self.steady.append((name, uid, key, device, self.login(name, key, device)))
        b.svc.worker.start()

    def login(self, name, key, device):
        status, body = self.b.call("POST", "/login", {"name": name, "key": key}, **device)
        return body["token"] if status == 200 else None

    def note(self, what):
        if len(self.bad) < 40:
            self.bad.append(what)

    def ask(self, who, method, path, body=None, ok=(200, 201)):
        name, _, _, device, token = who
        try:
            status, got = self.b.call(method, path, body, token=token, **device)
        except OSError as exc:
            self.note(f"{method} {path}: {type(exc).__name__}")
            return None
        self.count[status] += 1
        if status not in ok:
            self.note(f"{name} {method} {path.split('/')[1]}: {status} {str(got)[:80]}")
        return got

    def steady_user(self, who):
        rng = random.Random(who[0])
        while not self.stop.is_set():
            act = rng.randrange(5)
            if act == 0:
                self.ask(who, "POST", "/chat", {"message": "write a python function"})
            elif act == 1:
                made = self.ask(who, "POST", "/tasks", TASK, ok=(200, 201, 409))  # 409: too many waiting
                if made and "id" in made:
                    self.ask(who, "GET", "/tasks/" + made["id"])
            elif act == 2:
                me = self.ask(who, "GET", "/me")
                if me is not None and who[0] not in json.dumps(me):
                    self.note(f"{who[0]} was shown {me}")
            elif act == 3:
                self.ask(who, "GET", "/tasks")
            elif self.login(who[0], who[2], who[3]) is None:
                self.note(f"{who[0]}: a right key was refused")

    def run(self, *trouble):
        self.threads = [threading.Thread(target=self.steady_user, args=(w,), daemon=True) for w in self.steady for _ in range(2)]
        self.threads += [threading.Thread(target=self.guarded, args=(t,), daemon=True) for t in trouble]
        for t in self.threads:
            t.start()
        time.sleep(RUN_S)
        self.stop.set()
        for t in self.threads:
            t.join(90)
        if any(t.is_alive() for t in self.threads):
            self.note("a thread never came back: a deadlock")

    def guarded(self, work):
        try:
            while not self.stop.is_set():
                work()
        except Exception as exc:
            self.note(f"trouble maker: {type(exc).__name__}: {exc}"[:200])

    def logs_hold(self):
        root = self.b.root
        for path in [root / "auth.jsonl", *root.glob("users/*/journal.jsonl")]:
            if not verify(path, JOURNAL_KEY)[0]:
                self.note(f"{path.relative_to(root)} fails its check")
        for path in root.glob("users/*/audit.jsonl"):
            if not verify_log(path)[0]:
                self.note(f"{path.relative_to(root)} fails its check")

    def gone(self, uid):
        """A deleted account leaves nothing behind once the worker has gone round."""
        end = time.monotonic() + 5
        while time.monotonic() < end:
            left = [str(p.name) for p in [self.b.root / "users" / uid] if p.exists()]
            left += ["tasks"] if self.b.svc.background.list(uid) else []
            if not left:
                return
            time.sleep(0.1)
        self.note(f"deleted account left {left}")

    def verdict(self):
        seen = sum(self.count.values())
        assert not self.bad, f"{len(self.bad)} faults in {seen} requests: " + "; ".join(self.bad[:4])
        if seen < 60:
            raise RuntimeError(f"setup: only {seen} requests, this machine is too busy")


@probe("O01", "High", "Under load a signed-in user loses the session, sees another user, or gets an error")
def o01():
    with box() as b, quiet():
        load = Load(b)
        load.run()
        load.logs_hold()
        load.verdict()


@probe("O02", "High", "Accounts made, reset, disabled and deleted under load break other users or come back")
def o02():
    with box() as b, quiet():
        load, dead, n = Load(b), [], [0]

        def churn():
            n[0] += 1
            name = f"Temp{n[0]}x{threading.get_ident()}"
            made = b.svc.create_user(name)
            uid, device = made["user"]["id"], {"X_Device_Key": b.svc.add_device(name, "phone")["key"]}
            who = (name, uid, made["key"], device, load.login(name, made["key"], device))
            busy = [threading.Thread(target=load.ask, args=(who, "POST", p, body, (200, 201, 401, 403, 404, 409)))
                    for p, body in (("/chat", {"message": "write a python function"}), ("/tasks", TASK), ("/tasks", TASK))]
            for t in busy:
                t.start()
            if n[0] % 3 == 0:
                b.svc.reset_key(name)
                if b.svc.user_for_token(who[4]) is not None:
                    load.note("a session outlived a key reset")
            if n[0] % 3 == 1:
                b.svc.set_user_disabled(name, True)
            b.svc.delete_user(name, name)
            for t in busy:
                t.join()
            if b.svc.user_for_token(who[4]) is not None:
                load.note("a session outlived its account")
            dead.append(uid)
        load.run(churn, churn)
        for uid in dead:
            load.gone(uid)
        load.logs_hold()
        assert len(dead) > 3, f"setup: {len(dead)} deletes"
        load.verdict()


@probe("O03", "High", "Commands in other processes under load break signed-in users, or a deleted account comes back")
def o03():
    with box() as b, quiet():
        load, dead, n = Load(b, 4), [], [0]

        def commands():
            n[0] += 1
            name = f"Cli{n[0]}"
            code, out = cli(b, "adduser", name)
            if code:
                return load.note(f"adduser: {out[-150:]}")
            user = b.svc.find_user(name)
            key = b.svc.reset_key(name)["key"]
            device = {"X_Device_Key": b.svc.add_device(name, "phone")["key"]}
            who = (name, user.id, key, device, load.login(name, key, device))
            if who[4] is None:
                load.note("an account made by a command cannot sign in")
            stop = threading.Event()

            def use():
                while not stop.is_set():
                    load.ask(who, "POST", "/chat", {"message": "write a python function"}, (200, 401, 403, 404, 409))
                    load.ask(who, "POST", "/tasks", TASK, (200, 201, 401, 403, 404, 409))
            t = threading.Thread(target=use)
            t.start()
            try:
                for args, typed in ((("disable", name), ""), (("enable", name), ""), (("reset-key", name), ""), (("delete-user", name), name + "\n")):
                    code, out = cli(b, *args, typed=typed)
                    if code:
                        load.note(f"{args[0]}: {out[-150:]}")
            finally:
                stop.set()
                t.join()
            if b.svc.user_for_token(who[4]) is not None:
                load.note("a session outlived its account")
            dead.append(user.id)
            for row in b.svc.list_devices():  # a deleted account's device keeps its place: that is O11
                if row["user_id"] == user.id:
                    b.svc.revoke_device(row["id"])
        load.run(commands)
        for uid in dead:
            load.gone(uid)
        load.logs_hold()
        assert dead, "setup: nothing deleted; " + "; ".join(load.bad[:3])
        load.verdict()


@probe("O04", "Medium", "The kill switch or safe mode, flipped under load, locks up or lets a task start")
def o04():
    with box() as b, quiet():
        load = Load(b)

        def flip():
            b.svc.kill_set_global(True, "test")
            time.sleep(0.05)
            running = b.svc.background.active_owners()
            if running:
                load.note(f"tasks active while the kill switch is on: {len(running)} users")
            b.svc.safe_mode_set(True, "test")
            b.svc.safe_mode_set(False, "test")
            b.svc.kill_set_global(False, "test")
            time.sleep(0.05)
        load.run(flip)
        load.logs_hold()
        load.verdict()


@probe("O10", "Medium", "A command such as `kill on` crashes because the server is busy")
def o10():
    with box() as b, quiet():
        load, crashed = Load(b), []

        def commands():
            for state in ("on", "off"):
                code, out = cli(b, "kill", state, tries=1)
                crashed.append(out.strip().splitlines()[-1][:60] if code else "")
        load.run(commands, commands, commands)
        assert not any(crashed), (f"{sum(map(bool, crashed))} of {len(crashed)} `kill` commands ended in a crash and did nothing: "
                                  f"{next(filter(None, crashed))}")
        if len(crashed) < 6:
            raise RuntimeError(f"setup: only {len(crashed)} commands, this machine is too busy")


@probe("O11", "Medium", "Devices of deleted or disabled accounts keep their places, so the family cannot sign in")
def o11():
    bad = []
    for how in ("deleted", "disabled"):
        with box() as b, quiet():
            b.user("Owner")
            for i in range(b.svc.slots.limit):
                name = f"Guest{i}"
                _, key = b.user(name)
                b.login(name, key)
                if how == "deleted":
                    b.svc.delete_user(name, name)
                else:
                    b.svc.set_user_disabled(name, True)
            key = b.svc.reset_key("Owner")["key"]
            status = b.call("POST", "/login", {"name": "Owner", "key": key})[0]
            if status != 200:
                bad.append(f"{i + 1} accounts {how}, then the owner's right key gets {status}")
    assert not bad, "; ".join(bad)


@probe("O12", "Low", "The device key of a deleted account still counts as a trusted family device")
def o12():
    with box() as b, quiet():
        b.user("Owner")
        b.user("Ex")
        device = {"X_Device_Key": b.svc.add_device("Ex", "old phone")["key"]}
        b.svc.delete_user("Ex", "Ex")
        for _ in range(60):
            b.call("GET", "/me", src=ATTACKER, X_Device_Key="none")
        assert b.call("GET", "/me", src=ATTACKER, X_Device_Key="none")[0] == 429, "setup: not banned"
        got = b.call("GET", "/me", src=ATTACKER, **device)
        assert got[0] == 429, f"it passes a ban that stops strangers, and the device is still listed ({got[0]}: {got[1]})"


# --- the round 14 fixes ----------------------------------------------------------------------------

@probe("O05", "Low", "A disk that fills while the first admin key change writes its mark leaves no admin key")
def o05():
    with folder() as tmp:
        keys, real = AdminKeys(tmp), Path.write_text

        def full(self, text, *a, **k):
            if self.name == ROTATED_MARK:
                real(self, "")  # the file is made, then there is no room for its content
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(self, text, *a, **k)
        with mock.patch.object(Path, "write_text", full):
            try:
                keys.rotate()
            except OSError:
                pass
        assert keys.stored_digest() is None, "an empty mark is left: the old key is refused and the new one was never shown"


@probe("O06", "Medium", "Leftover files of a key change bring a retired admin key back")
def o06():
    bad = []
    for left in ("nothing", "an old .tmp", "an unfinished second change"):
        with folder() as tmp:
            keys = AdminKeys(tmp)
            keys.rotate()
            first = (tmp / ADMIN_FILE).read_text()
            if left == "an old .tmp":
                keys.rotate()
                (tmp / (ADMIN_FILE + ".tmp")).write_text(json.dumps({"digest": "00" * 32}))
            if left == "an unfinished second change":
                with mock.patch.object(os, "replace", side_effect=OSError(errno.ENOSPC, "full")):
                    try:
                        keys.rotate()
                    except OSError:
                        pass
                assert (tmp / ADMIN_FILE).read_text() == first, "setup"
            (tmp / ADMIN_FILE).unlink()
            if keys.stored_digest() is None:
                bad.append(left)
    assert not bad, "the key from before the change works again after admin.json is deleted, with " + ", ".join(bad)


@probe("O07", "Low", "The maker of a task hides another agent's 'stop' by taking the reader out of the task")
def o07():
    with atk_bridge.hub() as h:
        a, b, boss = h.agent("a"), h.agent("b"), h.agent("boss")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"}, token=a)
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"}, token=a)
        assert h.call("POST", "/v1/messages", {"to_task": "t", "body": "stop"}, token=boss)[0] == 201, "setup"
        h.call("DELETE", "/v1/tasks/t/members/b", token=a)
        seen = [m["body"] for m in h.call("GET", "/v1/agents/b/inbox", token=b)[1]["messages"]]
        assert "stop" in seen, "deleting the task is refused now, but removing b from it hides the same message from b"


@probe("O08", "Low", "A message sent while its task is being deleted is lost without a word")
def o08():
    with atk_bridge.hub() as h:
        a, boss = h.agent("a"), h.agent("boss")
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"}, token=a)
        real, sent, senders = h.bridge._execute, [], []

        def late(sql, args=()):
            answer = real(sql, args)
            if "from_agent != ?" in sql and "to_task" in sql and not senders:  # the check is done, the delete is not
                senders.append(threading.Thread(target=lambda: sent.append(
                    h.call("POST", "/v1/messages", {"to_task": "t", "body": "stop"}, token=boss)[0])))
                senders[0].start()
                senders[0].join(0.5)
            return answer
        with mock.patch.object(h.bridge, "_execute", late):
            status = h.call("DELETE", "/v1/tasks/t", token=a)[0]
        assert senders, "setup: the check was not seen"
        senders[0].join()
        assert (status, sent[0]) in ((200, 404), (409, 201)), f"delete got {status} and the message {sent[0]}"


@probe("O09", "Low", "Settings change although the user's journal cannot be written")
def o09():
    with box() as b, quiet():
        uid, _ = b.user()
        user = b.svc.find_user("Ana")
        for i in range(2):
            b.svc.put_settings(user, {"rules": f"rule {i}"})
        cut(b.root / "users" / uid / "journal.jsonl")
        try:
            b.svc.put_settings(user, {"rules": "changed"})
            return
        except Exception as exc:
            failed = type(exc).__name__
        assert "changed" not in json.dumps(b.svc.get_settings(user)), f"the answer was an error ({failed}), but the change is made"
