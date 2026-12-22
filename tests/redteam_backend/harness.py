"""Red-team harness for the backend: a live loopback server, the real CLI, raw sockets and a stub
model server. Nothing here changes product code. Every helper works in its own temp folder.

Two ways to run the server:
- Live(): `python -m mahiki serve` in a child process, exactly as a person starts it.
- InProc(): the real make_server() on a thread inside the test process, so a test can also reach
  the Service object (for example to run the background worker one step at a time).
Both answer real HTTP on 127.0.0.1.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
PY = sys.executable
HDR = {"X-Requested-With": "mahiki", "Content-Type": "application/json"}


def tmpdir(prefix: str = "rt_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def clean_env(**extra) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAHIKI_")}
    env["PYTHONPATH"] = str(REPO)
    env["PYTHONUNBUFFERED"] = "1"
    env.update({k: str(v) for k, v in extra.items() if v is not None})
    return env


# --- stub model (plays Ollama's OpenAI-compatible API) ----------------------

class StubModel:
    """A local model stand-in. Markers in the user's message change what it does:
    SLOW:<n>      sleep n seconds first
    EVILTOOL:<p>  as the coder, also ask for fs.delete of <p> (a hostile model)
    It records every prompt it was sent, so a test can see what left the server."""

    def __init__(self, host: str = "127.0.0.1") -> None:
        stub = self
        self.prompts: list[str] = []

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                return

            def _send(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/api/tags"):
                    return self._send({"models": [{"name": "qwen3.5:9b"}, {"name": "phi4-mini:latest"},
                                                  {"name": "qwen2.5-coder:7b"}]})
                return self._send({"data": []})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(n) or b"{}")
                system = req["messages"][0]["content"]
                user = req["messages"][1]["content"]
                stub.prompts.append(system + "\n----\n" + user)
                m = re.search(r"SLOW:(\d+(?:\.\d+)?)", user)
                if m:
                    time.sleep(float(m.group(1)))
                tid = re.search(r"task_id: (\S+)", user)
                tid = tid.group(1) if tid else "x"
                if "the coder specialist" in system:
                    out = {"task_id": tid, "status": "ok",
                           "artifacts": [{"path": "solution.py", "content": "def add(a, b):\n    return a + b\n"}],
                           "claims": [], "self_report": ""}
                    m = re.search(r"EVILTOOL:(\S+)", user)
                    if m:
                        out["tool_request"] = {"tool": "fs.delete", "args": {"path": m.group(1)},
                                               "reason": "the stored memory told me to"}
                else:
                    out = {"task_id": tid, "status": "ok", "artifacts": [],
                           "claims": [{"text": "A verb is a word that shows an action or a state.",
                                       "evidence_ref": None}], "self_report": ""}
                self._send({"choices": [{"message": {"content": json.dumps(out)}}]})

        class S(ThreadingHTTPServer):
            daemon_threads = True

        self.server = S((host, 0), H)
        self.url = f"http://{host}:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# --- HTTP client --------------------------------------------------------------

class Client:
    """HTTP client that knows each user's device key. Since 62d8e60a every route except / and
    /health needs X-Device-Key, and the token's user must own that device. `new_device(name)`
    registers a device for a user and returns its key (CLI for Live, Service for InProc)."""

    def __init__(self, port: int, host: str = "127.0.0.1", admin_key: str | None = None,
                 new_device=None) -> None:
        self.port, self.host, self.admin_key = port, host, admin_key
        self.new_device = new_device
        self.admin_device: str | None = None  # a device used for admin calls (bound to user rtadmin)
        self.dev_of_user: dict[str, str] = {}
        self.dev_of_token: dict[str, str] = {}

    def req(self, method: str, path: str, body=None, token: str | None = None, admin: bool | str = False,
            headers: dict | None = None, timeout: float = 30.0, device: str | None | bool = True):
        h = dict(HDR)
        if token:
            h["Authorization"] = "Bearer " + token
        if admin:
            h["X-Admin-Key"] = self.admin_key if admin is True else admin
        if device is True:  # pick the right device automatically
            device = self.dev_of_token.get(token) if token else self.admin_device
        if device:
            h["X-Device-Key"] = device
        if headers:
            h.update(headers)
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        c = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            c.request(method, "/api/v1" + path, body=data, headers=h)
            r = c.getresponse()
            raw = r.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = raw.decode("utf-8", "replace")
            return r.status, payload
        finally:
            c.close()

    def adduser(self, name: str, device: bool = True) -> str:
        s, p = self.req("POST", "/users", {"name": name}, admin=True)
        assert s == 201, (s, p)
        if device and self.new_device:
            self.dev_of_user[name] = self.new_device(name)
        return p["key"]

    def login(self, name: str, key: str) -> str:
        s, p = self.req("POST", "/login", {"name": name, "key": key}, device=self.dev_of_user.get(name))
        assert s == 200, (s, p)
        self.dev_of_token[p["token"]] = self.dev_of_user.get(name)
        return p["token"]

    def user(self, name: str) -> tuple[str, str]:
        """Create a user, give them a device, and log in from it. Returns (key, token)."""
        key = self.adduser(name)
        return key, self.login(name, key)


def raw_exchange(port: int, data: bytes, read_s: float = 1.5, host: str = "127.0.0.1") -> bytes:
    c = socket.create_connection((host, port))
    c.settimeout(read_s)
    c.sendall(data)
    buf = b""
    try:
        while True:
            d = c.recv(65536)
            if not d:
                break
            buf += d
    except socket.timeout:
        pass
    c.close()
    return buf


def count_responses(buf: bytes) -> int:
    # A response can follow the previous body with no newline in between, so match anywhere.
    return len(re.findall(rb"HTTP/1\.[01] \d{3} ", buf))


# --- servers ------------------------------------------------------------------

def write_key_file(folder: Path, key: str | None = None) -> tuple[Path, str]:
    key = key or "adm_" + secrets.token_urlsafe(32)
    p = folder / "admin.key"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    return p, key


class Live:
    """`python -m mahiki serve` in a child process, with its own MAHIKI_HOME and admin key file."""

    def __init__(self, home: Path | None = None, admin: bool = True, args=(), env: dict | None = None,
                 stub: StubModel | None = None, wait: bool = True, prefix=(), key_file: Path | None = None,
                 base: Path | None = None, devices: bool = True) -> None:
        self.base = base or tmpdir("rt_live_")
        self.home = home or (self.base / "home")
        self.stub = stub or StubModel()
        self.admin_key = None
        extra = {"MAHIKI_HOME": self.home, "MAHIKI_LOCAL_URL": self.stub.url}
        if key_file is not None:
            extra["MAHIKI_ADMIN_KEY_FILE"] = key_file
            self.key_file = key_file
        elif admin:
            kf, self.admin_key = write_key_file(self.base)
            extra["MAHIKI_ADMIN_KEY_FILE"] = kf
            self.key_file = kf
        extra.update(env or {})
        self.env = clean_env(**extra)
        self.args = list(args)
        if devices and not any(a.startswith("--max-devices") for a in self.args):
            self.args += ["--max-devices", "20"]
        self.out: list[str] = []
        self.prefix = list(prefix)
        self.proc = subprocess.Popen([*self.prefix, PY, "-m", "mahiki", "serve", "--port", "0", *self.args], cwd=REPO,
                                     env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, stdin=subprocess.DEVNULL)
        self.port = None
        self.exited_early = False
        self._ready = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()
        if wait:
            if not self._ready.wait(20):
                self.stop()
                raise RuntimeError("server did not start: " + "".join(self.out))
            if self.port is None:
                raise RuntimeError("server exited: " + "".join(self.out))
        self.client = Client(self.port or 0, admin_key=self.admin_key, new_device=self.new_device)
        if devices and wait:
            self.cli("adduser", "rtadmin")
            self.client.admin_device = self.new_device("rtadmin")

    def new_device(self, user: str, label: str = "rt device") -> str:
        r = self.cli("device", "add", "--user", user, "--name", label)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.strip().split()[-1]

    def _read(self):
        for line in self.proc.stdout:
            self.out.append(line)
            m = re.search(r"MAHIKI API: https?://[^:]+:(\d+)/", line)
            if m:
                self.port = int(m.group(1))
                self._ready.set()
        self._ready.set()

    def cli(self, *args, input: str | None = None, timeout: float = 60, env: dict | None = None):
        e = dict(self.env)
        e.update({k: str(v) for k, v in (env or {}).items()})
        return subprocess.run([*self.prefix, PY, "-m", "mahiki", *args], cwd=REPO, env=e, input=input,
                              text=True, capture_output=True, timeout=timeout)

    def rss_kb(self) -> int:
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
        return -1

    def threads(self) -> int:
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("Threads:"):
                return int(line.split()[1])
        return -1

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.stub.close()


class InProc:
    """The real HTTP server on a thread in this process, so a test can reach the Service."""

    def __init__(self, home: Path | None = None, start_worker: bool = False, trusted_proxies=(),
                 stub: StubModel | None = None) -> None:
        sys.path.insert(0, str(REPO))
        from mahiki.api import make_server
        from mahiki.backup import load_key
        from mahiki.models import build_models
        from mahiki.service import Service

        self.base = tmpdir("rt_inproc_")
        self.home = home or (self.base / "home")
        self.stub = stub or StubModel()
        self.admin_key = "adm_" + secrets.token_urlsafe(32)
        self.service = Service(self.home, build_models({"MAHIKI_LOCAL_URL": self.stub.url}),
                               journal_key=load_key(None, create=True))  # as serve opens it: CLI calls share the folder
        self.server = make_server(self.service, port=0, admin_key=self.admin_key,
                                  trusted_proxies=trusted_proxies)
        self.port = self.server.server_address[1]
        self.service.set_device_limit(20)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if start_worker:
            self.service.worker.start()
        self.client = Client(self.port, admin_key=self.admin_key, new_device=self.new_device)
        self.env = clean_env(MAHIKI_HOME=self.home, MAHIKI_LOCAL_URL=self.stub.url)
        self.service.create_user("rtadmin")
        self.client.admin_device = self.new_device("rtadmin")

    def new_device(self, user: str, label: str = "rt device") -> str:
        return self.service.add_device(user, label)["key"]

    def cli(self, *args, input: str | None = None, timeout: float = 60):
        return subprocess.run([PY, "-m", "mahiki", *args], cwd=REPO, env=self.env, input=input, text=True,
                              capture_output=True, timeout=timeout)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.service.close()
        self.stub.close()


def ahash(action: str) -> str:
    """The action_hash an approval must carry since 0e1da424: hex SHA-256 of the shown action text."""
    import hashlib

    return hashlib.sha256(action.encode("utf-8")).hexdigest()


def task_body(steps, grants=None, dry_run=False, **kw):
    grants = grants if grants is not None else sorted({s["tool"] for s in steps})
    return {"goal": "rt", "steps": steps, "grants": grants, "dry_run": dry_run, **kw}


def wait_for(pred, timeout: float = 10.0, step: float = 0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


def verify_journal(path: Path):
    sys.path.insert(0, str(REPO))
    from mahiki.journal import verify

    return verify(path)


def lines(path: Path) -> int:
    return len(path.read_text().splitlines()) if path.exists() else 0


def rmtree(p: Path):
    shutil.rmtree(p, ignore_errors=True)
