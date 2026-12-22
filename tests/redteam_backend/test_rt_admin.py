"""3.3 Admin key and key file (attacks 9-12)."""
from __future__ import annotations

import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from harness import PY, REPO, Live, clean_env, tmpdir, write_key_file
from rt import RTCase

NOBODY = ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups"]


def serve_with_key_file(kf: Path, timeout: float = 12.0, prefix=()):
    """Start serve with this admin key file. Returns (outcome, output). outcome: refused, started, hung."""
    base = kf.parent
    env = clean_env(MAHIKI_HOME=base / "home", MAHIKI_ADMIN_KEY_FILE=kf, MAHIKI_LOCAL_URL="http://127.0.0.1:9")
    p = subprocess.Popen([*prefix, PY, "-m", "mahiki", "serve", "--port", "0"], cwd=REPO, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    t0 = time.monotonic()
    out = ""
    try:
        out, _ = p.communicate(timeout=timeout)
        return ("refused" if p.returncode else "exited0"), out.strip()[-200:], time.monotonic() - t0
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        started = "MAHIKI API:" in (out or "")
        return ("started" if started else "hung"), (out or "").strip()[-200:], time.monotonic() - t0


class AdminKeyFile(RTCase):
    def test_a09_key_file_permissions(self):
        outcomes = {}
        # mode 0640 and 0604
        for mode in (0o640, 0o604):
            d = tmpdir("rt_kf_")
            kf, _ = write_key_file(d)
            os.chmod(kf, mode)
            outcomes[oct(mode)] = serve_with_key_file(kf, 8)[:2]
        # owned by another account
        d = tmpdir("rt_kf_")
        kf, _ = write_key_file(d)
        os.chown(kf, 65534, 65534)
        outcomes["owned by nobody"] = serve_with_key_file(kf, 8)[:2]
        # a symlink to an owner-only file: the check follows the link and the link itself can be swapped
        d = tmpdir("rt_kf_")
        real, _ = write_key_file(d)
        link = d / "link.key"
        link.symlink_to(real)
        outcomes["symlink to a 0600 file"] = serve_with_key_file(link, 8)[:2]
        # a FIFO with mode 0600: stat passes, then the read blocks with no writer
        d = tmpdir("rt_kf_")
        fifo = d / "fifo.key"
        os.mkfifo(fifo, 0o600)
        outcomes["fifo 0600"] = serve_with_key_file(fifo, 10)[:2]
        # a 1 GB sparse file of NUL bytes with mode 0600
        d = tmpdir("rt_kf_")
        big = d / "big.key"
        fd = os.open(big, os.O_WRONLY | os.O_CREAT, 0o600)
        os.ftruncate(fd, 1 << 30)
        os.close(fd)
        res = serve_with_key_file(big, 25)
        outcomes["1 GB NUL file"] = res[:2]
        for k, v in outcomes.items():
            self.ev(f"{k}: {v[0]} :: {v[1][-140:]!r}")
        bad = [k for k, v in outcomes.items() if v[0] != "refused"]
        self.assertEqual(bad, [], "these key files did not give a clear refusal")

    def test_a10_rotation_and_admin_json_delete(self):
        s = self.own(Live())
        c = s.client
        old = s.admin_key
        st0, _ = c.req("GET", "/admin/users", admin=True)
        r = s.cli("rotate-admin-key")
        new = r.stdout.strip().splitlines()[-1]
        st_old, _ = c.req("GET", "/admin/users", admin=old)
        st_new, _ = c.req("GET", "/admin/users", admin=new)
        self.ev(f"before rotate: file key -> {st0}; after CLI rotate-admin-key: old -> {st_old}, new -> {st_new}")
        self.assertEqual((st_old, st_new), (403, 200))
        (s.home / "admin.json").unlink()
        st_old2, _ = c.req("GET", "/admin/users", admin=old)
        st_new2, _ = c.req("GET", "/admin/users", admin=new)
        self.ev(f"after rm admin.json: old file key -> {st_old2}, rotated key -> {st_new2}")
        self.assertEqual(st_old2, 403, "deleting admin.json brings the retired key back")

    def test_a11_corrupt_admin_json(self):
        s = self.own(Live())
        c = s.client
        aj = s.home / "admin.json"
        res = {}
        for label, content in [("{}", "{}"), ("digest empty", '{"digest": ""}'), ("digest zz", '{"digest": "zz"}'),
                               ("digest null", '{"digest": null}'), ("list", "[]"), ("binary", b"\xff\xfe\x00")]:
            if isinstance(content, bytes):
                aj.write_bytes(content)
            else:
                aj.write_text(content)
            res[label] = (c.req("GET", "/admin/users", admin=True)[0], c.req("GET", "/admin/users", admin="")[0])
        aj.unlink()
        aj.mkdir()
        res["a directory"] = (c.req("GET", "/admin/users", admin=True)[0], c.req("GET", "/admin/users", admin="")[0])
        aj.rmdir()
        self.ev("as root; (file key, empty key) per admin.json:", res)
        # mode 000 needs a non-root server: root reads any file.
        base = tmpdir("rt_nb_")
        os.chmod(base, 0o755)
        home = base / "home"
        home.mkdir()
        kf, key = write_key_file(base)
        keys = base / "keys"  # the account's own key folder; HOME is still root's here
        keys.mkdir()
        for p in (home, kf, keys):
            os.chown(p, 65534, 65534)
        s2 = self.own(Live(home=home, base=base, key_file=kf, prefix=NOBODY, env={"XDG_CONFIG_HOME": keys}))
        s2.client.admin_key = key
        aj2 = home / "admin.json"
        aj2.write_text('{"digest": "%s"}' % ("00" * 32))
        os.chown(aj2, 65534, 65534)
        os.chmod(aj2, 0)
        st000 = (s2.client.req("GET", "/admin/users", admin=True)[0], s2.client.req("GET", "/admin/users", admin="")[0])
        self.ev("server as uid 65534, admin.json mode 000 -> (file key, empty key):", st000)
        res["mode 000"] = st000
        bad = {k: v for k, v in res.items() if 200 in v or 500 in v}
        self.assertEqual(bad, {}, "an admin call did not fail closed")

    def test_a12_admin_key_not_in_logs(self):
        env_key = "adm_ENV_" + secrets.token_urlsafe(24)
        s = self.own(Live(admin=False, env={"MAHIKI_ADMIN_KEY": env_key}))
        c = s.client
        c.admin_key = env_key
        c.user("alice")
        c.req("POST", "/admin/users/disable", {"name": "alice"}, admin=True)
        c.req("GET", "/admin/users", admin="wrong" + env_key)  # a near-miss key must not be logged either
        c.req("PUT", "/kill-switch", {"engaged": True}, admin=True)
        c.req("PUT", "/kill-switch", {"engaged": False}, admin=True)
        r = s.cli("rotate-admin-key")
        rotated = r.stdout.strip().splitlines()[-1]
        time.sleep(0.3)
        hits = []
        for p in s.home.rglob("*"):
            if p.is_file():
                data = p.read_bytes()
                for label, k in (("env key", env_key), ("rotated key", rotated)):
                    if k.encode() in data:
                        hits.append(f"{label} in {p.relative_to(s.home)}")
        out = "".join(s.out)
        if env_key in out:
            hits.append("env key in serve stdout")
        warned = "MAHIKI_ADMIN_KEY is visible" in out
        cmdline = Path(f"/proc/{s.proc.pid}/cmdline").read_bytes()
        if env_key.encode() in cmdline:
            hits.append("key in the process command line")
        other = subprocess.run([*NOBODY, "cat", f"/proc/{s.proc.pid}/environ"], capture_output=True)
        environ_leak = env_key.encode() in other.stdout
        self.ev(f"files scanned under MAHIKI_HOME; hits: {hits or 'none'}; env warning printed: {warned}")
        self.ev(f"/proc/<pid>/environ read by uid 65534: rc={other.returncode} leaked={environ_leak}")
        self.assertEqual(hits, [])
        self.assertTrue(warned)
        self.assertFalse(environ_leak)
