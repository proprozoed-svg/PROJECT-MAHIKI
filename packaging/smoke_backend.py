"""Start the packaged backend once, check its health route, then stop it.

Usage (from the repo root, after a build):
    python packaging/smoke_backend.py dist/mahiki        (macOS, Linux)
    python packaging/smoke_backend.py dist\\mahiki.exe   (Windows)

Uses a temp MAHIKI_HOME and a free port, so it never touches a real data folder.
Exits 0 only if GET /api/v1/health returns ok within the time limit.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop(proc: subprocess.Popen) -> None:
    """Stop the server and anything it started.

    A PyInstaller one-file build on Windows runs the real program in a child
    process. Ending only the launcher leaves the child holding users.db open,
    so on Windows the whole tree is ended with taskkill.
    """
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    binary = os.path.abspath(argv[1])
    if not os.path.isfile(binary):
        print(f"missing binary: {binary}")
        return 1
    port = free_port()
    url = f"http://127.0.0.1:{port}/api/v1/health"
    # ignore_cleanup_errors: a late file lock must not fail the check after it passed.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        env = dict(os.environ, MAHIKI_HOME=home)
        proc = subprocess.Popen(
            [binary, "serve", "--port", str(port)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        try:
            deadline = time.monotonic() + 60
            last_error = "no response"
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    print("server exited early:")
                    print(proc.stdout.read())
                    return 1
                try:
                    with urllib.request.urlopen(url, timeout=3) as r:
                        body = json.loads(r.read().decode("utf-8"))
                    if r.status == 200 and body.get("ok") is True and body.get("server") == "mahiki":
                        print(f"health ok: {body}")
                        return 0
                    last_error = f"unexpected: {r.status} {body}"
                except Exception as exc:  # server still starting
                    last_error = repr(exc)
                time.sleep(1)
            print(f"health check failed: {last_error}")
            return 1
        finally:
            stop(proc)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
