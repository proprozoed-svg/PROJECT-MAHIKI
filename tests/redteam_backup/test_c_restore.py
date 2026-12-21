"""Section F: restore safety, run through the real command line and a real running server."""
import http.client
import json
import os
import re
import subprocess
import sys
import time

import pytest

from .common import B, REPO, cli, journal_home, last_line, make_home, proof, service, short


def _start_server(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAHIKI_")}
    env["MAHIKI_HOME"] = str(home)
    p = subprocess.Popen([sys.executable, "-u", "-m", "mahiki", "serve", "--port", "0"], cwd=REPO, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.time() + 30
    while time.time() < deadline:
        line = p.stdout.readline()
        m = re.search(r"http://127\.0\.0\.1:(\d+)/api/v1", line)
        if m:
            return p, int(m.group(1))
    p.kill()
    pytest.skip("server did not start")


def _post(port, path, body, token=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json", "X-Requested-With": "mahiki"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    c.request("POST", path, json.dumps(body), headers)
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"{}")


def test_a31_restore_while_server_runs_refused(tmp):
    home = tmp / "home"; uid, key = make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    server, port = _start_server(home)
    try:
        st, body = _post(port, "/api/v1/login", {"name": "Asha", "key": key})
        token = body.get("token")
        _, conv = _post(port, "/api/v1/conversations", {}, token)
        _post(port, "/api/v1/chat", {"message": "before", "conversation": conv.get("id")}, token)  # workspace open
        r = cli(["restore", str(arc), "--overwrite"], home)
        st2, _ = _post(port, "/api/v1/chat", {"message": "written after the restore", "conversation": conv.get("id")}, token)
        time.sleep(0.3)
    finally:
        server.terminate(); server.wait(10)
    errs = [l for l in server.stdout.read().splitlines() if "Error" in l]
    aside = sorted(tmp.glob("home.replaced-*"))
    def holds(root):
        return sum(1 for f in root.rglob("*") if f.is_file() and b"written after the restore" in f.read_bytes())
    live_lines, aside_lines = holds(home), (holds(aside[0]) if aside else 0)
    proof(f"server running; `restore --overwrite` rc={r.returncode}: {short(r.stdout, 90)}; then login={st}, chat={st2}; "
          f"files holding the new chat: live folder={live_lines}, moved-aside folder={aside_lines}; server log: {errs[-1:] }")
    assert r.returncode != 0, "restore ran under a live server; its writes now land in the moved-aside folder"


def test_a33_crash_between_renames_then_serve(tmp, monkeypatch):
    home = tmp / "home"; make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    real = os.replace
    calls = []

    def crashing_replace(a, b):
        calls.append((a, b))
        if len(calls) == 2:
            raise KeyboardInterrupt("power cut")  # stand-in for kill -9 / power loss
        return real(a, b)

    monkeypatch.setattr(B.os, "replace", crashing_replace)
    with pytest.raises(KeyboardInterrupt):
        B.restore_backup(arc, home, overwrite=True)
    monkeypatch.setattr(B.os, "replace", real)
    exists_after_crash = home.exists()
    # what `serve` does first: build a Service on the data folder
    r = cli(["kill", "status"], home)
    fresh = home.exists() and not any((home / "users").glob("*/memory.db"))
    proof(f"crash after old folder moved aside: home exists={exists_after_crash}; next start rc={r.returncode} "
          f"'{last_line(r.stdout)}'; it created a fresh EMPTY install={fresh}; leftovers={sorted(p.name for p in tmp.iterdir())}")
    assert not fresh, "next start silently initialises an empty install next to the real data"


def test_a34_restore_into_nonempty_without_overwrite(tmp):
    home = tmp / "home"; make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    before = sorted(p.relative_to(home).as_posix() for p in home.rglob("*"))
    r = cli(["restore", str(arc)], home)
    after = sorted(p.relative_to(home).as_posix() for p in home.rglob("*"))
    proof(f"restore into non-empty folder, no --overwrite -> rc={r.returncode}: {short(r.stdout)}; unchanged={before == after}")
    assert r.returncode == 2 and before == after


def test_a35_old_backup_reverts_key_reset_silently(tmp):
    home = tmp / "home"; uid, old_key = make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    svc = service(home)
    try:
        svc.reset_key("Asha")  # e.g. the old key leaked
    finally:
        svc.close()
    r = cli(["restore", str(arc), "--overwrite"], home)
    svc = service(home)
    try:
        svc.login("Asha", old_key); revived = True
    except Exception:  # noqa: BLE001
        revived = False
    finally:
        svc.close()
    said = r.stdout.replace(str(tmp), "<tmp>").lower()
    warned = any(w in said for w in ("warn", "revert", "key"))
    proof(f"restore of pre-reset backup: rc={r.returncode} '{short(r.stdout, 110)}'; leaked old key works again={revived}; warned={warned}")
    assert warned or not revived, "restore silently brings back a revoked key"


def test_a36_restored_tree_modes(tmp):
    home = tmp / "home"; make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    target = tmp / "restored"
    r = cli(["restore", str(arc)], target, umask=0o022)
    loose = []
    for p in [target, *target.rglob("*")]:
        mode = p.stat().st_mode & 0o777
        if mode & 0o077:
            loose.append(f"{p.relative_to(tmp).as_posix()}={oct(mode)}")
    proof(f"CLI restore under umask 022 (rc={r.returncode}); group/other-readable: {len(loose)} e.g. {loose[:3]}")
    assert not loose


def test_n03_restore_staging_left_world_readable_on_crash(tmp, monkeypatch):
    """NEW: SIGKILL during extraction leaves .mahiki-restore-* next to the data folder (finally never runs)."""
    home = tmp / "home"; make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    code = (f"import sys,os; sys.path.insert(0,{str(REPO)!r}); os.umask(0o022)\n"
            "from mahiki import backup as B\n"
            "real=B.verify_tree\n"
            "def stop(*a,**k): os.kill(os.getpid(), 9)\n"
            "B.verify_tree=stop\n"
            f"B.restore_backup({str(arc)!r}, {str(tmp / 'target')!r})\n")
    subprocess.run([sys.executable, "-c", code], capture_output=True)
    left = sorted(tmp.glob(".mahiki-restore-*"))
    files = [p for p in left[0].rglob("*") if p.is_file()] if left else []
    loose = [f"{p.name}={oct(p.stat().st_mode & 0o777)}" for p in files if p.stat().st_mode & 0o044]
    proof(f"kill -9 during restore: leftover staging={[p.name for p in left]} with {len(files)} files; readable by others: {loose[:3]}")
    assert not loose, "a crashed restore leaves a full copy of every user's data, readable by other accounts"
