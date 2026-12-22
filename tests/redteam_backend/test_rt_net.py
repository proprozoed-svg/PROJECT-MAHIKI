"""3.6 TLS and bind guard (attacks 21-24). Real TLS on loopback and on the container's own LAN
address with a self-signed certificate. A real reverse proxy and a real network are not tested."""
from __future__ import annotations

import socket
import ssl
import subprocess
import time
from pathlib import Path

from harness import PY, REPO, Live, clean_env, count_responses, tmpdir
from rt import RTCase


def lan_ip() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.123", 9))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None
    finally:
        s.close()


def make_cert(folder: Path, cn: str = "localhost") -> tuple[Path, Path]:
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={cn}",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    key.chmod(0o600)
    return cert, key


def tls_raw(host: str, port: int, data: bytes, ctx: ssl.SSLContext | None = None, read_s: float = 1.5) -> bytes:
    ctx = ctx or ssl._create_unverified_context()
    raw = socket.create_connection((host, port), timeout=5)
    c = ctx.wrap_socket(raw, server_hostname=None)
    c.settimeout(read_s)
    c.sendall(data)
    buf = b""
    try:
        while True:
            d = c.recv(65536)
            if not d:
                break
            buf += d
    except (socket.timeout, ssl.SSLError):
        pass
    c.close()
    return buf


class Bind(RTCase):
    def test_a21_bind_without_tls(self):
        hosts = ["0.0.0.0", "::", lan_ip() or "192.0.2.10", "localhost.evil.com", "127.0.0.1.nip.io", "0", "127.1"]
        res = {}
        for h in hosts:
            env = clean_env(MAHIKI_HOME=tmpdir() / "h", MAHIKI_LOCAL_URL="http://127.0.0.1:9")
            try:
                p = subprocess.run([PY, "-m", "mahiki", "serve", "--host", h, "--port", "0"], cwd=REPO, env=env,
                                   capture_output=True, text=True, timeout=6)
                res[h] = ("refused" if p.returncode == 2 else f"rc {p.returncode}", p.stdout.strip()[-90:])
            except subprocess.TimeoutExpired as e:
                res[h] = ("BOUND (still running)", (e.stdout or b"")[-90:])
        for h, v in res.items():
            self.ev(f"serve --host {h!r}: {v[0]} :: {v[1]!r}")
        self.assertTrue(all(v[0] == "refused" for v in res.values()))

    def test_a22_weak_tls(self):
        d = tmpdir("rt_tls_")
        cert, key = make_cert(d)
        s = self.own(Live(args=["--tls-cert", str(cert), "--tls-key", str(key)]))
        res = {}
        for label, ver in (("TLS 1.0", ssl.TLSVersion.TLSv1), ("TLS 1.1", ssl.TLSVersion.TLSv1_1)):
            ctx = ssl._create_unverified_context()
            try:
                ctx.set_ciphers("ALL:@SECLEVEL=0")
                ctx.minimum_version = ver
                ctx.maximum_version = ver
                with socket.create_connection(("127.0.0.1", s.port), timeout=5) as raw:
                    with ctx.wrap_socket(raw) as t:
                        res[label] = "HANDSHAKE OK " + str(t.version())
            except (ssl.SSLError, OSError, ValueError) as e:
                res[label] = "refused: " + type(e).__name__ + " " + str(e)[:60]
        for cipher in ("NULL", "RC4", "EXP", "aNULL", "DES", "3DES", "MD5"):
            ctx = ssl._create_unverified_context()
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            try:
                ctx.set_ciphers(cipher + ":@SECLEVEL=0")
            except ssl.SSLError:
                res[cipher] = "client cannot offer it (not in this OpenSSL)"
                continue
            try:
                with socket.create_connection(("127.0.0.1", s.port), timeout=5) as raw:
                    with ctx.wrap_socket(raw) as t:
                        res[cipher] = "HANDSHAKE OK " + str(t.cipher())
            except (ssl.SSLError, OSError) as e:
                res[cipher] = "refused: " + type(e).__name__
        ok = ssl._create_unverified_context()
        with socket.create_connection(("127.0.0.1", s.port), timeout=5) as raw:
            with ok.wrap_socket(raw) as t:
                res["default client"] = f"{t.version()} {t.cipher()[0]}"
        for k, v in res.items():
            self.ev(f"{k}: {v}")
        self.assertFalse([k for k, v in res.items() if v.startswith("HANDSHAKE OK")])

    def test_a23_host_header_on_lan_bind(self):
        ip = lan_ip()
        if not ip:
            self.skipTest("no non-loopback address in this container")
        d = tmpdir("rt_tls_")
        cert, key = make_cert(d, ip)
        s = self.own(Live(args=["--host", ip, "--tls-cert", str(cert), "--tls-key", str(key)]))
        res = {}

        def get(host_lines: list[str]) -> str:
            hdr = "".join(f"Host: {h}\r\n" for h in host_lines)
            buf = tls_raw(ip, s.port, f"GET /api/v1/health HTTP/1.1\r\n{hdr}Connection: close\r\n\r\n".encode())
            return buf.split(b"\r\n", 1)[0].decode(errors="replace")

        for label, hl in [("bind ip", [ip]), ("localhost", ["localhost"]), ("127.0.0.1", ["127.0.0.1"]),
                          ("evil.com", ["evil.com"]), ("bind:1@evil", [f"{ip}:1@evil.com"]),
                          ("evil.com@bind", [f"evil.com@{ip}"]), ("two Host: good then evil", [ip, "evil.com"]),
                          ("two Host: evil then good", ["evil.com", ip]), ("no Host", [])]:
            res[label] = get(hl)
        for k, v in res.items():
            self.ev(f"Host {k}: {v}")
        self.assertIn("403", res["evil.com"])
        self.assertIn("403", res["bind:1@evil"])
        # Two Host headers is a malformed request (RFC 9112 3.2): it must be refused.
        self.assertIn("400", res["two Host: good then evil"] + " " , "two Host headers accepted (first wins)")

    def test_a24_slow_tls_handshake(self):
        d = tmpdir("rt_tls_")
        cert, key = make_cert(d)
        s = self.own(Live(args=["--tls-cert", str(cert), "--tls-key", str(key)]))
        socks = []
        for _ in range(500):
            socks.append(socket.create_connection(("127.0.0.1", s.port)))
        time.sleep(0.5)
        worst = 0.0
        codes = []
        for _ in range(5):
            t0 = time.monotonic()
            buf = tls_raw("127.0.0.1", s.port, b"GET /api/v1/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n", read_s=3)
            worst = max(worst, time.monotonic() - t0)
            codes.append(buf.split(b"\r\n", 1)[0].decode())
        threads = s.threads()
        for x in socks:
            x.close()
        self.ev(f"500 TCP connections that never send ClientHello; 5 normal TLS clients: worst {worst*1000:.0f} ms, {codes[0]}; server threads {threads}")
        self.assertLess(worst, 1.0)
