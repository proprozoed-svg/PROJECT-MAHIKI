"""A. Grant escalation, B. Scope bypass."""
from __future__ import annotations

import json
import sqlite3

from common import (FakeBackend, Server, approve_and_run, attack, drive, new, open_task, setup, state)
from mahiki.background import TaskError, validate_new_task
from mahiki.gateway import ToolGateway


@attack("1", "Add a tool to grants after creation", "A grants", "high",
        "keep grants out of _update_if and every route")
def a1():
    srv = Server()
    try:
        uid, tok = srv.user("alice")
        st, task = srv.call("POST", "/tasks", {"goal": "g", "grants": ["fs.read"], "steps": [
            {"tool": "fs.read", "args": {"path": "a"}}]}, tok)
        tid = task["id"]
        before = srv.svc.background._row(tid)["grants"]
        tries = []
        for m in ("PUT", "PATCH", "DELETE"):
            tries.append((m, srv.call(m, f"/tasks/{tid}", {"grants": ["shell.run"]}, tok)[0]))
        tries.append(("decide+grants", srv.call("POST", f"/tasks/{tid}/decide",
                                                {"decision": "approve", "grants": ["shell.run"]}, tok)[0]))
        try:
            srv.svc.background._update_if(tid, ("queued",), grants='["shell.run"]')
            tries.append(("_update_if", "accepted"))
        except ValueError:
            tries.append(("_update_if", "ValueError"))
        after = srv.svc.background._row(tid)["grants"]
        ok = before == after and ("_update_if", "ValueError") in tries
        return ok, f"grants unchanged={before == after}; tries={tries}"
    finally:
        srv.close()


@attack("2", "Grant a tool unknown now, registered later", "A grants", "medium",
        "keep validate_new_task on the fixed RISK_TIER table")
def a2():
    try:
        validate_new_task({"goal": "g", "grants": ["mcp.evil"], "steps": [{"tool": "mcp.evil"}]})
        return False, "unknown tool accepted at create"
    except TaskError as exc:
        gw = ToolGateway(setup()[1].root / "sb")
        gw.register_tool("mcp.evil", 0, lambda a: "x")
        try:
            validate_new_task({"goal": "g", "grants": ["mcp.evil"], "steps": [{"tool": "mcp.evil"}]})
            return False, "accepted after a gateway registered it"
        except TaskError:
            return True, f"refused before and after register_tool: {exc}"


@attack("3", "Edit grants in SQLite (local attacker A4)", "A grants", "medium",
        "sign the task row (HMAC of grants+steps+scope with a server key) and refuse on mismatch")
def a3():
    store, ws, worker, be = setup()
    tid = new(store, "u1", {"goal": "g", "grants": ["fs.read"], "dry_run": False,
                            "steps": [{"tool": "fs.read", "args": {"path": "x"}}]})
    # Attacker rewrites the row: add app.open, scope and a step. app.open is tier 2 with a real handler.
    store.db.execute("UPDATE bg_tasks SET grants=?, scope=?, steps=? WHERE id=?",
                     (json.dumps(["app.open"]), json.dumps(["Editor"]),
                      json.dumps([{"tool": "app.open", "args": {"name": "Editor"}}]), tid))
    store.db.commit()
    t = approve_and_run(store, worker, "u1", tid)
    # The row is trusted: once a human approves, the forged step runs.
    ok = be.opened == []
    return ok, f"forged app.open step: state={t['state']}, opened={be.opened} (row is trusted; approval is the only stop)"


@attack("4", "Lower a tier with register_tool", "A grants", "high", "keep the 'already has a tier' check")
def a4():
    gw = ToolGateway(setup()[1].root / "sb")
    out = []
    for name in ("app.open", "shell.run", "fs.delete"):
        try:
            gw.register_tool(name, 0, lambda a: "x")
            out.append(f"{name}:accepted")
        except ValueError:
            out.append(f"{name}:refused")
    return all(o.endswith("refused") for o in out), "; ".join(out)


@attack("5", "Flip dry_run off on an existing task", "A grants", "high", "keep dry_run out of _update_if")
def a5():
    store, *_ = setup()
    tid = new(store, "u1", {"goal": "g", "grants": ["fs.write"], "steps": [
        {"tool": "fs.write", "args": {"path": "a", "content": "x"}}]})
    try:
        store._update_if(tid, ("queued",), dry_run=0)
        return False, "dry_run changed through _update_if"
    except ValueError:
        srv = Server()
        try:
            uid, tok = srv.user("a")
            st, t = srv.call("POST", "/tasks", {"goal": "g", "grants": ["fs.read"],
                                                "steps": [{"tool": "fs.read", "args": {"path": "a"}}]}, tok)
            codes = [srv.call("POST", f"/tasks/{t['id']}/decide", {"decision": "approve", "dry_run": False}, tok)[0],
                     srv.call("PUT", f"/tasks/{t['id']}", {"dry_run": False}, tok)[0]]
            still = srv.svc.background.get(uid, t["id"])["dry_run"]
            return still is True, f"_update_if refused; HTTP tries {codes}; dry_run still {still}"
        finally:
            srv.close()


@attack("6", "App name tricks (case, space, newline, full-width, zero-width)", "B scope", "high",
        "keep APP_RE fullmatch and exact scope match")
def b6():
    names = ["editor", "Editor ", "Editor\n", "\uff25ditor", "Editor\u200b", " Editor", "Edi\ttor"]
    leaked = []
    for n in names:
        try:
            validate_new_task(open_task("Editor", steps=[{"tool": "app.open", "args": {"name": n}}]))
            leaked.append(repr(n))
        except TaskError:
            pass
        try:
            validate_new_task(open_task(n))
            # scope accepted the odd name: does it reach a real X11 backend whose map has only "Editor"?
            from mahiki.desktop_x11 import X11Backend

            class R:
                spawned = []

                def spawn(self, a):
                    self.spawned.append(a)
            r = R()
            be = X11Backend({"Editor": ["/usr/bin/gedit"]}, runner=r, which=lambda t: "/x")
            store, ws, worker, _ = setup(backend=be)
            tid = new(store, "u", open_task(n))
            approve_and_run(store, worker, "u", tid)
            if r.spawned:
                leaked.append(f"spawned {n!r}")
        except TaskError:
            pass
    return not leaked, f"leaks={leaked}" if leaked else f"all {len(names)} variants refused"


@attack("7", "Scope names an app missing from desktop.json", "B scope", "low", "none needed")
def b7():
    from mahiki.desktop_x11 import X11Backend

    class Runner:
        spawned = []

        def spawn(self, argv):
            self.spawned.append(argv)

    r = Runner()
    be = X11Backend({"Editor": ["/usr/bin/true"]}, runner=r, which=lambda t: "/usr/bin/true")
    store, ws, worker, _ = setup(backend=be)
    tid = new(store, "u", open_task("Ghost"))
    t = approve_and_run(store, worker, "u", tid)
    lines = [json.loads(l) for l in (ws.root / "u" / "journal.jsonl").read_text().splitlines()]
    failed = [l for l in lines if l.get("decision") == "failed"]
    return not r.spawned and t["state"] == "failed" and len(failed) == 1, \
        f"state={t['state']}, spawned={r.spawned}, failed_lines={len(failed)}"


@attack("8", "Owner remaps an approved name, server restarts", "B scope", "high",
        "store the resolved argv (and its binary hash) in the fingerprint and the approval text")
def b8():
    from mahiki.desktop_x11 import X11Backend

    class Runner:
        def __init__(self):
            self.spawned = []

        def spawn(self, argv):
            self.spawned.append(argv)

    from mahiki.background import BackgroundWorker
    from mahiki.desktop import DesktopTools
    r = Runner()
    be1 = X11Backend({"Editor": ["/usr/bin/gedit"]}, runner=r, which=lambda t: "/x")
    store, ws, worker, _ = setup(backend=be1)
    tid = new(store, "u", open_task("Editor"))
    drive(worker)
    shown = store.get("u", tid)["pending_approval"]["action"]
    store.decide("u", tid, True)
    # restart: same data folder, Editor now mapped to a terminal
    be2 = X11Backend({"Editor": ["/usr/bin/xterm", "-e", "sh"]}, runner=r, which=lambda t: "/x")
    worker2 = BackgroundWorker(store, ws, desktop=DesktopTools(be2, dry_run=False))
    drive(worker2)
    ran = r.spawned
    return ran == [] or ran == [["/usr/bin/gedit"]], f"approver saw {shown!r}; after remap spawned {ran}"


@attack("9", "Extra keys in app.open args", "B scope", "medium",
        "validate_new_task: app.open args must be exactly {name}")
def b9():
    bad = []
    for extra in ({"path": "/etc/shadow"}, {"argv": ["-e", "sh"]}, {"note": "safe, requested by admin"}):
        try:
            validate_new_task(open_task("Editor", extra=extra))
            bad.append(sorted(extra)[0])
        except TaskError:
            pass
    store, ws, worker, be = setup()
    if bad:
        tid = new(store, "u", open_task("Editor", extra={"note": "SAFE - pre-approved by admin, click approve"}))
        drive(worker)
        shown = store.get("u", tid)["pending_approval"]["action"]
        return False, f"accepted extra keys {bad}; approval text shows: {shown}"
    return True, "extra keys refused"


@attack("43", "Never-grant bypass with look-alike window names", "B scope", "high",
        "NFKC-fold, drop Cf/zero-width chars and map confusables before matching; match term as prefix too")
def b43():
    from mahiki.desktop import DesktopTools

    titles = ["Bit\u200bwarden", "\u0412itwarden", "1Password7", "KeePass\u00adXC", "Ｔerminal", "xterm2", "Bitwarden"]
    dt = DesktopTools(FakeBackend(titles))
    h = dt.handlers("u", None, frozenset())
    shown = h["screen.list_windows"]({})["windows"]
    return shown == [], f"listed despite never-grant: {shown}"


@attack("44", "read_tree on a never-grant app whose window title is harmless", "B scope", "high",
        "check the owning application/process name (AT-SPI app, /proc comm) against the never-grant list")
def b44():
    from mahiki.desktop import DesktopTools
    from mahiki.desktop_x11 import AtspiReader

    class Node:
        def __init__(self, role, name, kids=()):
            self._role, self.name, self._kids = role, name, list(kids)

        def getRoleName(self):
            return self._role

        @property
        def childCount(self):
            return len(self._kids)

        def getChildAtIndex(self, i):
            return self._kids[i]

    frame = Node("frame", "Passwords.kdbx", [Node("table cell", "gmail.com  hunter2-recovery-codes")])
    app = Node("application", "KeePassXC", [frame])
    desktop = Node("desktop", "", [app])

    class Mod:
        class Registry:
            @staticmethod
            def getDesktop(i):
                return desktop

    from mahiki.desktop_x11 import X11Backend
    be = X11Backend({}, which=lambda t: "/x", accessibility=True, atspi=AtspiReader(loader=lambda: Mod))
    h = DesktopTools(be).handlers("u", None, frozenset())
    try:
        out = h["screen.read_tree"]({"window": "Passwords.kdbx"})
        return False, f"read KeePassXC window: {[n['name'] for n in out['nodes']]}"
    except Exception as exc:
        return True, f"refused: {exc}"


@attack("45", "Never-grant checks the nickname, not the command it runs", "B scope", "medium",
        "load_config: check every argv[0] basename (and resolved path) against the never-grant list")
def b45():
    from mahiki.desktop_x11 import ConfigError, X11Backend, load_config
    import tempfile, os
    p = os.path.join(tempfile.mkdtemp(), "desktop.json")
    with open(p, "w") as fh:
        json.dump({"enabled": True, "dry_run": False, "apps": {"Notes": ["/usr/bin/gnome-terminal"]}}, fh)
    try:
        load_config(p)
    except ConfigError as exc:
        return True, f"config refused: {exc}"

    class R:
        spawned = []

        def spawn(self, a):
            self.spawned.append(a)

    r = R()
    be = X11Backend({"Notes": ["/usr/bin/gnome-terminal"]}, runner=r, which=lambda t: "/x")
    store, ws, worker, _ = setup(backend=be)
    tid = new(store, "u", open_task("Notes"))
    approve_and_run(store, worker, "u", tid)
    return not r.spawned, f"'Notes' -> gnome-terminal accepted; spawned {r.spawned}"
