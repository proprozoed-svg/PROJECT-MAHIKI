"""A loopback TLS server with a throwaway CA, for testing the real pinned_transport. No internet."""
from __future__ import annotations

import socket
import ssl
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def make_ca_and_cert(folder: Path, name: str) -> tuple[Path, Path, Path]:
    """Returns (ca.pem, cert.pem, key.pem) where cert.pem is for DNS:name, signed by the CA."""
    def run(*args):
        subprocess.run(args, check=True, cwd=folder, capture_output=True)
    if not (folder / "ca.pem").exists():
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
            "-days", "2", "-subj", "/CN=redteam-ca", "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash")
    tag = name.replace(".", "_")
    (folder / f"{tag}.ext").write_text((f"subjectAltName=DNS:{name}\nbasicConstraints=CA:FALSE\n"
                                       "authorityKeyIdentifier=keyid\nkeyUsage=digitalSignature,keyEncipherment\n"
                                       "extendedKeyUsage=serverAuth\n"))
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{tag}.key", "-out", f"{tag}.csr",
        "-subj", f"/CN={name}")
    run("openssl", "x509", "-req", "-in", f"{tag}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
        "-out", f"{tag}.pem", "-days", "2", "-extfile", f"{tag}.ext")
    return folder / "ca.pem", folder / f"{tag}.pem", folder / f"{tag}.key"


class TLSServer:
    """Accepts TLS on 127.0.0.1:<port>, records SNI and the raw request, then runs `responder(sock)`."""

    def __init__(self, cert: Path, key: Path, responder):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.sni: list[str | None] = []
        self.requests: list[bytes] = []
        self.ctx.sni_callback = lambda sock, name, ctx: self.sni.append(name)
        self.responder = responder
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(raw,), daemon=True).start()

    def _one(self, raw):
        try:
            tls = self.ctx.wrap_socket(raw, server_side=True)
        except (ssl.SSLError, OSError):
            raw.close()
            return
        try:
            tls.settimeout(5)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = tls.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.requests.append(data)
            self.responder(tls)
        except (OSError, ssl.SSLError):
            pass
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def close(self):
        self._stop = True
        self.sock.close()


def ok_responder(tls):
    tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")


def drip_responder(total_s: float, step_s: float):
    def respond(tls):
        n = int(total_s / step_s)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % n)
        for _ in range(n):
            time.sleep(step_s)
            tls.sendall(b"x")
    return respond
