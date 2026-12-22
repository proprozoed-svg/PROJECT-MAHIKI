"""3.9 CLI input (attacks 33-36). The real `python -m mahiki` in temp folders."""
from __future__ import annotations

import os
import socket
import stat
import subprocess
import time
from pathlib import Path

from harness import PY, REPO, InProc, Live, StubModel, clean_env, tmpdir
from rt import RTCase


def cli(home: Path, *args, input=None, env=None, timeout=60, prefix=()):
    e = clean_env(**{"MAHIKI_HOME": home, "MAHIKI_LOCAL_URL": "http://127.0.0.1:9", **(env or {})})
    return subprocess.run([*prefix, PY, "-m", "mahiki", *args], cwd=REPO, env=e, input=input, text=True,
                          capture_output=True, timeout=timeout)


def snapshot(root: Path) -> set[str]:
    return {str(p) for p in root.rglob("*")} if root.exists() else set()


KILL_AT = """
import os, sys
sys.argv = ['mahiki', 'delete-user', 'victim']
import mahiki.users as U, shutil
where = os.environ['RT_KILL_AT']
if where == 'before_row':
    U.Users.delete_row = lambda self, uid, name: os._exit(9)
elif where == 'mid_rmtree':
    real = os.unlink
    n = {'k': 0}
    def unlink(p, *a, **k):
        n['k'] += 1
        if n['k'] == 3:
            os._exit(9)
        return real(p, *a, **k)
    os.unlink = unlink
from mahiki.__main__ import main
sys.exit(main())
"""


class Cli(RTCase):
    def test_a33_delete_user_confirm_and_crash_finish(self):
        home = tmpdir("rt_cli_") / "h"
        cli(home, "adduser", "Victim")
        res = {}
        for label, typed in (("lower case", "victim\n"), ("trailing space", "Victim \n"), ("Ctrl-D", ""),
                             ("leading space", " Victim\n")):
            r = cli(home, "delete-user", "Victim", input=typed)
            res[label] = (r.returncode, r.stdout.strip().splitlines()[-1])
        still = "Victim" in cli(home, "users").stdout
        self.ev("confirm variants:", res, "; user still there:", still)
        self.assertTrue(all(v[1].endswith("Not deleted.") for v in res.values()) and still)
        # crash between folder removal and row removal, then crash in the middle of the folder removal
        outcomes = {}
        for where in ("before_row", "mid_rmtree"):
            h = tmpdir("rt_cli_") / "h"
            r = cli(h, "adduser", "victim")
            key = r.stdout.strip().split()[-1]
            # give the user some files so there is something to remove
            from mahiki.service import Service  # noqa: E402

            svc = Service(h, models=None)
            u = svc.users.find("victim")
            with svc.workspaces.locked(u.id) as ws:
                ws.history.create(); ws.memory.write("a fact", "user", "user")
            svc.close()
            e = clean_env(MAHIKI_HOME=h, MAHIKI_LOCAL_URL="http://127.0.0.1:9", RT_KILL_AT=where)
            k = subprocess.run([PY, "-c", KILL_AT], cwd=REPO, env=e, input="victim\n", text=True, capture_output=True)
            users_out = cli(h, "users").stdout.strip()
            login = cli(h, "chat", "--user", "victim", input="", env={"MAHIKI_KEY": key}).stdout.strip()[-40:]
            f = cli(h, "delete-user", "victim", "--finish", input="victim\n")
            again = cli(h, "users").stdout.strip()
            folder_left = list((h / "users").glob("*"))
            outcomes[where] = (k.returncode, users_out[-40:], login, f.returncode, f.stdout.strip().splitlines()[-1][:60],
                               again[-40:], len(folder_left))
            self.ev(f"killed at {where}: rc {k.returncode}; users -> {users_out[-40:]!r}; login -> {login!r}; "
                    f"--finish rc {f.returncode} {f.stdout.strip().splitlines()[-1][:60]!r}; users after -> {again[-30:]!r}; folders left {len(folder_left)}")
        for where, o in outcomes.items():
            self.assertEqual(o[3], 0, f"--finish failed after a crash at {where}")
            self.assertEqual(o[6], 0)

    def test_a34_init_twice_and_guided_dry_run(self):
        base = tmpdir("rt_init_")
        home = base / "h"
        before = snapshot(base)
        answers = "\n" + "y\n" + "\n" + "Prozoe\n" + "1\n"
        r = cli(home, "init", "--guided", "--dry-run", input=answers)
        created = snapshot(base) - before
        self.ev(f"init --guided --dry-run (answered yes to admin key file): rc {r.returncode}; files created: {sorted(created) or 'none'}")
        r1 = cli(home, "init", "--name", "Prozoe", input="\n")
        r2 = cli(home, "init", "--name", "Prozoe", input="\n")
        k1 = [l for l in r1.stdout.splitlines() if "k_" in l]
        k2 = [l for l in r2.stdout.splitlines() if "k_" in l]
        users = cli(home, "users").stdout.strip().splitlines()
        self.ev(f"init twice: first printed a key line: {bool(k1)}; second printed a key line: {bool(k2)}; users: {users}")
        self.ev("second init said:", [l for l in r2.stdout.splitlines() if "Already" in l])
        # guided init on an existing folder never makes a second user or overwrites the key file
        kf = home / "admin.key"
        kf.write_text("keep-this-key-0123456789\n"); kf.chmod(0o600)
        r3 = cli(home, "init", "--guided", input="\n" + "y\n" + "\n" + "Other\n" + "1\n")
        users3 = cli(home, "users").stdout.strip().splitlines()
        self.ev(f"guided init again: users {users3}; key file kept: {kf.read_text().strip() == 'keep-this-key-0123456789'}")
        self.assertEqual(created, set())
        self.assertTrue(k1 and not k2)
        self.assertEqual(len(users), 1)
        self.assertEqual(len(users3), 1)

    def test_a35_hostile_env(self):
        res = {}
        # MAHIKI_HOME is a symlink to another folder
        real = tmpdir("rt_env_")
        link = tmpdir("rt_env_") / "link"
        link.symlink_to(real, target_is_directory=True)
        r = cli(link, "users")
        res["home is a symlink"] = (r.returncode, (r.stdout + r.stderr).strip()[-80:])
        # world-writable home with other people's files in it (stands in for MAHIKI_HOME=/ or $HOME)
        ww = tmpdir("rt_env_")
        os.chmod(ww, 0o777)
        shared = ww / "someone_elses"
        shared.mkdir(); os.chmod(shared, 0o755)
        (shared / "public.txt").write_text("x"); os.chmod(shared / "public.txt", 0o644)
        r = cli(ww, "users")
        modes = {p.name: oct(p.stat().st_mode & 0o777) for p in (ww, shared, shared / "public.txt")}
        res["world-writable home"] = (r.returncode, (r.stdout + r.stderr).strip()[-60:], "modes after:", modes)
        # path with a newline
        nl = tmpdir("rt_env_") / "a\nb"
        r = cli(nl, "users")
        res["home with a newline"] = (r.returncode, (r.stdout + r.stderr).strip()[-60:])
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        # MAHIKI_LOCAL_URL pointing off this machine: does chat text leave, and is there a warning?
        ip = None
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.123", 9)); ip = s.getsockname()[0]
        finally:
            s.close()
        remote = StubModel(host=ip)
        try:
            srv = self.own(Live(stub=remote))
        except RuntimeError as e:
            self.ev(f"MAHIKI_LOCAL_URL={remote.url} (not loopback): serve refused to start: {str(e)[-150:]!r}")
            self.assertEqual(modes[shared.name], "0o755", "startup silently chmods other people's files under MAHIKI_HOME")
            return
        c = srv.client
        _, tok = c.user("alice")
        c.req("POST", "/chat", {"message": "my private diary entry SECRET-DIARY"}, token=tok)
        leaked = any("SECRET-DIARY" in p for p in remote.prompts)
        out = "".join(srv.out)
        warned = "MAHIKI_LOCAL_URL" in out or "not loopback" in out.lower() or "WARNING" in out
        dr = cli(srv.home, "doctor", env={"MAHIKI_LOCAL_URL": remote.url})
        self.ev(f"MAHIKI_LOCAL_URL={remote.url} (not loopback): chat text sent there: {leaked}; serve printed a warning: {warned}")
        self.ev("doctor says:", [l.strip()[:120] for l in dr.stdout.splitlines() if "LOCAL_URL" in l or "loopback" in l.lower()][:3])
        self.assertTrue(warned or not leaked, "chat text goes to a non-loopback model URL with no warning")
        self.assertEqual(modes[shared.name], "0o755", "startup silently chmods other people's files under MAHIKI_HOME")

    def test_a36_models_set(self):
        home = tmpdir("rt_models_") / "h"
        res = {}
        for name in ("../../etc/x", "a" * 65, "qwen;rm -rf /", "x:../../y", "qwen3.5:9b"):
            r = cli(home, "models", "set", "chat", name)
            res[name[:20]] = (r.returncode, r.stdout.strip()[:60])
        mode = oct((home / "models.json").stat().st_mode & 0o777) if (home / "models.json").exists() else None
        r = cli(home, "users")  # a later start: does it fix the mode?
        mode2 = oct((home / "models.json").stat().st_mode & 0o777)
        for k, v in res.items():
            self.ev(f"models set chat {k!r}: {v}")
        self.ev(f"models.json mode right after set: {mode}; after the next command: {mode2} (umask of this shell is 022)")
        self.assertEqual([k for k, v in res.items() if v[0] == 0], ["qwen3.5:9b"])
        self.assertEqual(mode, "0o600", "models.json is written world-readable")
