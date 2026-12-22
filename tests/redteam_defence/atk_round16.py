"""Group K: attacks on the round 15 fixes (PR #34, written against f904cc47)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import atk_bridge
from atk_round15 import TASK, cli
from atk_writeahead import cut, folder, quiet
from common import ATTACKER, PROBES, ROOT, Box, box, probe
from mahiki import safe_mode
from mahiki.background import validate_new_task

PROBES.clear()  # the files imported for their helpers run as groups of their own


def switched_on(home):
    """What the data itself says: (kill switch, safe mode, active tasks)."""
    try:
        db = sqlite3.connect(f"file:{home / 'background.db'}?mode=ro", uri=True)
        kill = bool(db.execute("SELECT engaged FROM bg_kill WHERE id = 1").fetchone()[0])
        active = db.execute("SELECT COUNT(*) FROM bg_tasks WHERE state IN ('queued', 'running', 'needs_approval')").fetchone()[0]
        db.close()
    except (sqlite3.Error, TypeError):
        kill, active = None, None
    return kill, safe_mode.engaged(home), active


def command(home, *args, env=None, timeout=200):
    done = subprocess.run([sys.executable, "-m", "mahiki", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "MAHIKI_HOME": str(home), "PYTHONPATH": str(ROOT), **(env or {})})
    return done.returncode, done.stdout + done.stderr


def armed_home(tmp):
    """A home with one waiting background task."""
    b = Box(tmp / "home")
    try:
        uid, key = b.user()
        b.login("Ana", key)
        for _ in range(3):
            b.svc.workspaces.for_user(uid).journal.append(uid, "chat")
        b.svc.background.create(uid, validate_new_task(TASK))
    finally:
        b.close()
    return tmp / "home", uid


def _garbage(name):
    def do(home, uid):
        (home / name).write_bytes(b"{\x00not json")
    return do


HARM = {
    "a cut login log": lambda h, u: cut(h / "auth.jsonl"),
    "a cut user journal": lambda h, u: cut(h / "users" / u / "journal.jsonl"),
    "a deleted login log": lambda h, u: (h / "auth.jsonl").unlink(),
    "a broken users.db": _garbage("users.db"),
    "a broken notify.json": _garbage("notify.json"),
    "a broken models.json": _garbage("models.json"),
    "a broken thermal.json": _garbage("thermal.json"),
    "a broken outbox": _garbage("notify/outbox.db"),
    "a broken admin.json": _garbage("admin.json"),
    "a folder in place of the login log": lambda h, u: ((h / "auth.jsonl").unlink(), (h / "auth.jsonl").mkdir()),
    "a missing users folder": lambda h, u: shutil.rmtree(h / "users"),
    "a broken task database": _garbage("background.db"),
    "a broken safe mode file": _garbage("safe_mode.json"),
}


@probe("K01", "High", "`kill on` or `safe-mode on` with something broken claims ON when it is not, or gives no clear answer")
def k01():
    bad = []
    for what, harm in HARM.items():
        for args in (("kill", "on"), ("safe-mode", "on")):
            with folder() as tmp:
                home, uid = armed_home(tmp)
                harm(home, uid)
                code, out = command(home, *args)
                kill, safe, active = switched_on(home)
                on = (kill and not active) if args[0] == "kill" else safe
                says_on = " ON" in out and code == 0
                clear = says_on or ("NOT confirmed" in out and code != 0)
                if says_on and not on:
                    bad.append(f"{args[0]} with {what}: says ON, is not")
                elif not clear:
                    bad.append(f"{args[0]} with {what}: {code}, {out.strip().splitlines()[-1][:90] if out.strip() else 'nothing'}")
                elif not says_on and "database" not in what:
                    bad.append(f"{args[0]} with {what}: not confirmed")
    assert not bad, f"{len(bad)}: " + "; ".join(bad)


@probe("K02", "Medium", "`kill on` gives up, or claims ON, while another process holds the task database")
def k02():
    with folder() as tmp:
        home, _ = armed_home(tmp)
        hold = sqlite3.connect(home / "background.db", isolation_level=None, check_same_thread=False)
        hold.execute("BEGIN EXCLUSIVE")
        threading.Timer(12, lambda: hold.execute("COMMIT")).start()
        code, out = command(home, "kill", "on")
        kill, _, active = switched_on(home)
        hold.close()
        assert code == 0 and " ON" in out and kill and not active, f"{code}, kill={kill}, active={active}: {out[-150:]}"


@probe("K03", "Medium", "`kill on` for a folder without a server answers ON, so the owner believes that the real one stopped")
def k03():
    with folder() as tmp:
        code, out = command(tmp / "typo", "kill", "on")
        assert not (code == 0 and " ON" in out and str(tmp / "typo") not in out and "no " not in out.lower()), (
            f"MAHIKI_HOME pointed at a folder that does not exist: a new empty home was made and the answer was {out.strip()!r}, "
            "without a word about the folder")


@probe("K04", "High", "A running server goes on starting tasks after `kill on` or `safe-mode on` from a command")
def k04():
    bad = []
    for args in (("kill", "on"), ("safe-mode", "on")):
        with box() as b, quiet():
            uid, _ = b.user()
            b.svc.worker.start()
            code, out = cli(b, *args)
            assert code == 0, out
            time.sleep(0.5)
            try:
                b.svc.background.create(uid, validate_new_task(TASK))
            except Exception:
                continue
            time.sleep(2)
            state = b.svc.background.list(uid)[0]["state"]
            if state not in ("queued", "cancelled", "failed"):
                bad.append(f"{args[0]}: a task went to {state}")
    assert not bad, "; ".join(bad)


@probe("K05", "Medium", "Accounts deleted or disabled by a command keep device places, or an enabled one stays locked out")
def k05():
    bad = []
    for how in ("delete-user", "disable"):
        with box() as b, quiet():
            _, owner = b.user("Owner")
            keys = {}
            for i in range(b.svc.slots.limit):
                _, keys[f"Guest{i}"] = b.user(f"Guest{i}")
                b.login(f"Guest{i}", keys[f"Guest{i}"])
            for name in keys:
                code, out = cli(b, how, name, typed=name + "\n")
                assert code == 0, out
            token = b.call("POST", "/login", {"name": "Owner", "key": owner})
            if token[0] != 200:
                bad.append(f"after {how}: owner gets {token[0]}")
            if how == "disable":
                assert cli(b, "enable", "Guest0")[0] == 0
                got = b.call("POST", "/login", {"name": "Guest0", "key": keys["Guest0"]})[0]
                if got != 200:
                    bad.append(f"an account that is enabled again gets {got}")
    assert not bad, "; ".join(bad)


@probe("K06", "Low", "The phone of a disabled account still counts as a trusted family device")
def k06():
    with box() as b, quiet():
        b.user("Owner")
        b.user("Off")
        device = {"X_Device_Key": b.svc.add_device("Off", "phone")["key"]}
        b.svc.set_user_disabled("Off", True)
        for _ in range(60):
            b.call("GET", "/me", src=ATTACKER, X_Device_Key="none")
        assert b.call("GET", "/me", src=ATTACKER, X_Device_Key="none")[0] == 429, "setup: not banned"
        got = b.call("GET", "/me", src=ATTACKER, **device)[0]
        assert got == 429, f"it passes a ban that stops strangers ({got}); deleted accounts were closed, disabled ones were not"


@probe("K07", "Low", "Stopping one's own tasks answers with an error although they were stopped")
def k07():
    with folder() as tmp, quiet():
        home, uid = armed_home(tmp)
        cut(home / "users" / uid / "journal.jsonl")
        b = Box(home)
        try:
            user = b.svc.find_user("Ana")
            try:
                b.svc.stop_my_tasks(user)
                failed = None
            except Exception as exc:
                failed = type(exc).__name__
            active = uid in b.svc.background.active_owners()
        finally:
            b.close()
        assert not active, "the tasks were not stopped"
        assert failed is None, f"the user's journal is damaged: the tasks did stop, but the answer is an error ({failed})"


@probe("K08", "Medium", "Taking an agent out of a task shows it later messages, or hides or repeats earlier ones")
def k08():
    with atk_bridge.hub() as h:
        a, b, boss = h.agent("a"), h.agent("b"), h.agent("boss")

        def say(text):
            assert h.call("POST", "/v1/messages", {"to_task": "t", "body": text}, token=boss)[0] == 201

        def inbox():
            return [m["body"] for m in h.call("GET", "/v1/agents/b/inbox", token=b)[1]["messages"]]
        h.call("POST", "/v1/tasks", {"id": "t", "label": "T"}, token=a)
        h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"}, token=a)
        say("1")
        for _ in range(3):  # out, in, out: the last removal must not hide anything from the time inside
            h.call("DELETE", "/v1/tasks/t/members/b", token=a)
            h.call("POST", "/v1/tasks/t/members", {"agent_id": "b"}, token=a)
        say("2")
        h.call("DELETE", "/v1/tasks/t/members/b", token=a)
        assert h.call("DELETE", "/v1/tasks/t/members/b", token=a)[0] == 404, "removed twice"
        say("later")
        assert inbox() == ["1", "2"], f"b sees {inbox()}"
        assert h.call("DELETE", "/v1/tasks/t", token=a)[0] == 409 and h.call("DELETE", "/v1/tasks/t")[0] == 200
        h.call("POST", "/v1/tasks", {"id": "t", "label": "new"}, token=a)
        say("private")
        assert inbox() == [], f"b sees {inbox()} of a new task with the old name"


@probe("K09", "Medium", "The permission fix at start skips files or follows links while the folder changes")
def k09():
    from mahiki.perms import secure_tree
    with folder() as tmp:
        home, stop, outside = tmp / "home", threading.Event(), tmp / "outside"
        home.mkdir()
        outside.write_text("x")
        os.chmod(outside, 0o644)
        for i in range(200):
            (home / f"f{i}").write_text("x")
            os.chmod(home / f"f{i}", 0o666)

        def churn():
            n = 0
            while not stop.is_set():
                n += 1
                p = home / f"tmp{n % 50}"
                p.write_text("x")
                p.unlink()
        t = threading.Thread(target=churn)
        t.start()
        try:
            for _ in range(30):
                secure_tree(home)
        finally:
            stop.set()
            t.join()
        loose = [p.name for p in home.glob("f*") if p.stat().st_mode & 0o077]
        assert not loose and outside.stat().st_mode & 0o777 == 0o644, f"{len(loose)} files left open"
