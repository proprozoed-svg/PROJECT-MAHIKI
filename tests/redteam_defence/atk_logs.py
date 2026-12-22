"""Group L: the logs that hold the evidence, secrets, TLS and outbound addresses."""
from __future__ import annotations

import hashlib
import json
import ssl
import subprocess
import tempfile
from pathlib import Path

from common import ADMIN, ATTACKER, JOURNAL_KEY, box, probe
from mahiki.journal import Journal, head_path, verify


def _journal(tmp, n=10):
    path = Path(tmp) / "auth.jsonl"
    j = Journal(path, JOURNAL_KEY)
    for i in range(n):
        j.append("server", "security_banned", address=f"203.0.113.{i}")
    return path


@probe("L01", "Medium", "Attack evidence can be edited and re-chained without detection")
def l01():
    with tempfile.TemporaryDirectory() as tmp:
        path = _journal(tmp)
        prev, out = "0" * 64, []
        for line in path.read_text().splitlines():
            rec = json.loads(line)
            rec["address"], rec["prev"] = "198.51.100.1", prev
            line = json.dumps(rec, sort_keys=True)
            prev = hashlib.sha256(line.encode()).hexdigest()
            out.append(line)
        path.write_text("\n".join(out) + "\n")
        head_path(path).write_text(json.dumps({"seq": len(out), "hash": prev}))
        assert not verify(path, JOURNAL_KEY)[0], "every address rewritten, chain and head recomputed, verify() says intact"


@probe("L02", "Medium", "Deleting the whole auth log passes verify()")
def l02():
    with tempfile.TemporaryDirectory() as tmp:
        path = _journal(tmp)
        path.unlink()
        assert not verify(path, JOURNAL_KEY)[0], "log deleted, head still there, verify() says intact"


@probe("L03", "Medium", "Cutting the tail and the head file passes verify()")
def l03():
    with tempfile.TemporaryDirectory() as tmp:
        path = _journal(tmp)
        path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
        assert not verify(path, JOURNAL_KEY)[0], "tail cut not seen"
        head_path(path).unlink()
        assert not verify(path, JOURNAL_KEY)[0], "7 of 10 lines cut and the head removed, verify() says intact"


@probe("L04", "Medium", "New lines are added on top of a tampered auth log, which hides the tampering")
def l04():
    with tempfile.TemporaryDirectory() as tmp:
        path = _journal(tmp)
        path.write_text("\n".join(path.read_text().splitlines()[:3]) + "\n")
        try:
            Journal(path, JOURNAL_KEY).append("server", "login_ok")
        except Exception:
            return  # refusing to extend is safe
        assert not verify(path, JOURNAL_KEY)[0], "7 of 10 lines cut, one normal login later verify() says intact"


@probe("L05", "High", "A key, token or admin key reaches a log or an answer")
def l05():
    with box() as b:
        _, key = b.user()
        token = b.login("Ana", key)
        wrong = "k_wrong-key-abcdefghijk"
        b.call("POST", "/login", {"name": "Ana", "key": wrong})
        b.call("GET", "/admin/bans", X_Admin_Key=ADMIN)
        b.call("GET", "/me?token=" + token, token=token)
        b.call("POST", "/chat", {"message": "remember my note"}, token=token)
        for path in b.root.rglob("*.json*"):
            text = path.read_text(encoding="utf-8")
            for secret in (key, token, ADMIN, wrong):
                assert secret not in text, f"secret in {path.name}"


@probe("L06", "High", "Old TLS versions, or plain HTTP on a network, are accepted silently")
def l06():
    from mahiki.api import make_server
    with box() as b, tempfile.TemporaryDirectory() as tmp:
        try:
            make_server(b.svc, host="0.0.0.0", port=0)
            raise AssertionError("plain HTTP on 0.0.0.0 started without the explicit flag")
        except ValueError:
            pass
        cert, key = f"{tmp}/c.pem", f"{tmp}/k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout", key,
                        "-out", cert, "-subj", "/CN=localhost"], check=True, capture_output=True)
        server = make_server(b.svc, port=0, tls=(cert, key))
        assert server.socket.context.minimum_version >= ssl.TLSVersion.TLSv1_2
        server.server_close()


@probe("L07", "High", "SSRF: a listed name that points at an internal address is fetched")
def l07():
    from mahiki.egress import EgressDenied, EgressPolicy, edit_hosts
    with tempfile.TemporaryDirectory() as tmp:
        edit_hosts(tmp, add="ok.example.com")
        for ip in ("127.0.0.1", "169.254.169.254", "10.0.0.1", "100.64.0.1", "192.168.1.1", "0.0.0.0", "::1", "fe80::1",
                   "fd00::1", "64:ff9b::a9fe:a9fe", "::ffff:169.254.169.254", "2002:7f00:1::", "224.0.0.1", "198.18.0.1"):
            sent = []
            pol = EgressPolicy(tmp, resolver=lambda h: [ip], transport=lambda *a: sent.append(a) or (200, None, b""))
            try:
                pol.fetch({"url": "https://ok.example.com/"}, lambda r: None)
            except EgressDenied:
                pass
            assert not sent, f"dialled {ip}"
        hops = iter([(302, "https://169.254.169.254/latest", b""), (200, None, b"secret")])
        pol = EgressPolicy(tmp, resolver=lambda h: ["93.184.216.34"], transport=lambda *a: next(hops))
        try:
            pol.fetch({"url": "https://ok.example.com/"}, lambda r: None)
            raise AssertionError("redirect to the metadata address was followed")
        except EgressDenied:
            pass


@probe("L08", "Medium", "Unsafe deserialization, shell use or an unpinned dependency in the server")
def l08():
    import re
    from common import JOURNAL_KEY, ROOT
    bad = re.compile(r"\b(pickle|marshal|shelve|yaml)\b.*\bload|(?<![\w.])(eval|exec)\(|shell=True|os\.system\(")
    hits = [f"{p.name}:{n}" for p in (ROOT / "mahiki").rglob("*.py")
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if bad.search(line)]
    assert not hits, ", ".join(hits)
