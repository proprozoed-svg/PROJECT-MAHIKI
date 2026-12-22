"""Live smoke test: a real `mahiki serve` process, real CLI commands on the same data folder, and
plain HTTP calls. Run from the repo root:  python3 scripts/smoke_test.py  (prints a results table).

Uses a fresh temporary data folder and a loopback port. Chat is not run (no local model here).
"""
from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("SMOKE_PORT", "8802"))
RESULTS: list[tuple[str, str, str, bool]] = []


def cli(home: str, *args: str, admin: bool = False) -> tuple[int, str]:
    env = {**os.environ, "MAHIKI_HOME": home, "PYTHONPATH": str(REPO)}
    out = subprocess.run([sys.executable, "-m", "mahiki", *args], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=60)
    return out.returncode, out.stdout + out.stderr


def http_call(method: str, path: str, body=None, device=None, token=None, admin=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=15)
    h = {"Host": "127.0.0.1", "X-Requested-With": "mahiki", "Content-Type": "application/json"}
    if device:
        h["X-Device-Key"] = device
    if token:
        h["Authorization"] = "Bearer " + token
    if admin:
        h["X-Admin-Key"] = admin
    conn.request(method, path, json.dumps(body) if body is not None else None, h)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        return resp.status, json.loads(data or b"{}")
    except ValueError:
        return resp.status, {}


def check(step: str, expected: str, got: str, ok: bool) -> None:
    RESULTS.append((step, expected, got, ok))


def wait_for(fn, seconds: float = 10.0):
    end = time.time() + seconds
    while time.time() < end:
        try:
            value = fn()
        except OSError:  # the server is still starting
            value = None
        if value:
            return value
        time.sleep(0.3)
    return None


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="mahiki-smoke-")
    home = os.path.join(tmp, "home")
    os.makedirs(home)
    admin_key = "adm_smoke_" + secrets.token_urlsafe(24)
    keyfile = os.path.join(tmp, "admin.key")
    with open(keyfile, "w") as fh:
        fh.write(admin_key + "\n")
    os.chmod(keyfile, 0o600)
    keys: dict[str, str] = {}
    for name in ("Asha", "Ben", "Cy", "Dee"):
        code, text = cli(home, "adduser", name)
        keys[name] = re.search(r"Key \(shown once[^)]*\): (\S+)", text).group(1)
    devices: dict[str, str] = {}
    for name in ("Asha", "Ben", "Cy", "Dee"):
        code, text = cli(home, "device", "add", "--user", name, "--name", f"{name}'s phone")
        devices[name] = re.search(r"\(shown once[^)]*\): (dk_\S+)", text).group(1)
    code, text = cli(home, "device", "list")
    ids = {}
    for name in ("Asha", "Ben", "Cy", "Dee"):
        m = re.search(rf"^(\w{{12}})\s+{name}\s+\"{name}'s phone\"", text, re.M)
        ids[name] = m.group(1) if m else ""
    check("device add (CLI)", "key shown once", "dk_ key printed", bool(devices["Asha"]))

    env = {**os.environ, "MAHIKI_HOME": home, "MAHIKI_ADMIN_KEY_FILE": keyfile, "PYTHONPATH": str(REPO)}
    server = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(PORT)], cwd=REPO,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        ready = wait_for(lambda: http_call("GET", "/api/v1/health")[0] == 200)
        check("server starts", "health 200", "ready" if ready else "not ready", bool(ready))
        s, b = http_call("GET", "/api/v1/health")
        check("GET /health without a device", "200", str(s), s == 200)
        s, _ = http_call("POST", "/api/v1/login", {"name": "Asha", "key": keys["Asha"]})
        check("login without a device key", "401", str(s), s == 401)

        s, body = http_call("POST", "/api/v1/login", {"name": "Asha", "key": keys["Asha"]}, device=devices["Asha"])
        tok = body.get("token", "")
        check("login with device key", "200 + token", str(s), s == 200 and bool(tok))
        s, body = http_call("GET", "/api/v1/me", device=devices["Asha"], token=tok)
        check("GET /me", "200, Asha", f"{s} {body.get('user', {}).get('name')}", s == 200)

        s, body = http_call("POST", "/api/v1/tasks", {"goal": "write a note", "grants": ["fs.write"],
                            "steps": [{"tool": "fs.write", "args": {"path": "note.txt", "content": "hi"}}],
                            "dry_run": False}, device=devices["Asha"], token=tok)
        tid = body.get("id", "")
        final = wait_for(lambda: (lambda t: t if t.get("state") in ("done", "failed") else None)(
            http_call("GET", f"/api/v1/tasks/{tid}", device=devices["Asha"], token=tok)[1]), 15)
        check("tier 1 write task runs", "done", (final or {}).get("state", "timeout"),
              bool(final) and final.get("state") == "done")

        s, body = http_call("POST", "/api/v1/tasks", {"goal": "delete a file", "grants": ["fs.delete"],
                            "steps": [{"tool": "fs.delete", "args": {"path": "note.txt"}}], "dry_run": False},
                            device=devices["Asha"], token=tok)
        tid3 = body.get("id", "")
        waiting = wait_for(lambda: (lambda t: t if t.get("state") == "needs_approval" else None)(
            http_call("GET", f"/api/v1/tasks/{tid3}", device=devices["Asha"], token=tok)[1]), 15)
        shown = (waiting or {}).get("pending_approval", {}).get("action", "")
        check("tier 3 waits for approval", "needs_approval", "needs_approval" if waiting else "no", bool(waiting))
        s, _ = http_call("POST", f"/api/v1/tasks/{tid3}/decide", {"decision": "approve", "key": keys["Asha"]},
                         device=devices["Asha"], token=tok)
        check("approve without action_hash", "400", str(s), s == 400)
        import hashlib
        digest = hashlib.sha256(shown.encode()).hexdigest()
        s, _ = http_call("POST", f"/api/v1/tasks/{tid3}/decide",
                         {"decision": "approve", "key": keys["Asha"], "action_hash": "0" * 64},
                         device=devices["Asha"], token=tok)
        check("approve with a changed action hash", "409", str(s), s == 409)
        s, _ = http_call("POST", f"/api/v1/tasks/{tid3}/decide",
                         {"decision": "approve", "key": keys["Asha"], "action_hash": digest},
                         device=devices["Asha"], token=tok)
        check("approve with the shown action's hash", "200", str(s), s == 200)
        final3 = wait_for(lambda: (lambda t: t if t.get("state") in ("done", "failed") else None)(
            http_call("GET", f"/api/v1/tasks/{tid3}", device=devices["Asha"], token=tok)[1]), 15)
        check("approved delete runs once", "done", (final3 or {}).get("state", "timeout"),
              bool(final3) and final3.get("state") == "done")

        s, body = http_call("GET", "/api/v1/policy", device=devices["Asha"], token=tok)
        check("GET /policy with no file", "state none", str(body.get("state")), body.get("state") == "none")
        s, body = http_call("GET", "/api/v1/audit/summary", device=devices["Asha"], token=tok)
        check("GET /audit/summary", "chain_ok true, safe_mode false",
              f"chain_ok={body.get('chain_ok')} safe_mode={body.get('safe_mode')}",
              body.get("chain_ok") is True and body.get("safe_mode") is False)

        # Device limit: Asha is active; Ben and Cy fill the other two slots; Dee gets 429.
        for name in ("Ben", "Cy"):
            s, _ = http_call("POST", "/api/v1/login", {"name": name, "key": keys[name]}, device=devices[name])
        s, body = http_call("POST", "/api/v1/login", {"name": "Dee", "key": keys["Dee"]}, device=devices["Dee"])
        check("fourth device over the limit", "429, names the active devices",
              f"{s} {'names listed' if 'phone' in body.get('error', '') else body.get('error', '')}",
              s == 429 and "phone" in body.get("error", ""))

        # Approval lock: five wrong keys lock approvals only, and login still works.
        s, body = http_call("POST", "/api/v1/tasks", {"goal": "delete again", "grants": ["fs.delete"],
                            "steps": [{"tool": "fs.delete", "args": {"path": "other.txt"}}], "dry_run": False},
                            device=devices["Asha"], token=tok)
        tid4 = body.get("id", "")
        wait_for(lambda: (lambda t: t if t.get("state") == "needs_approval" else None)(
            http_call("GET", f"/api/v1/tasks/{tid4}", device=devices["Asha"], token=tok)[1]), 15)
        codes = [http_call("POST", f"/api/v1/tasks/{tid4}/decide",
                           {"decision": "approve", "key": "wrong", "action_hash": digest},
                           device=devices["Asha"], token=tok)[0] for _ in range(5)]
        s, _ = http_call("POST", f"/api/v1/tasks/{tid4}/decide",
                         {"decision": "approve", "key": keys["Asha"], "action_hash": digest},
                         device=devices["Asha"], token=tok)
        s2, _ = http_call("POST", "/api/v1/login", {"name": "Asha", "key": keys["Asha"]}, device=devices["Asha"])
        check("five wrong approval keys", "403 x5", " ".join(str(c) for c in codes), codes == [403] * 5)
        check("approvals locked after that", "429", str(s), s == 429)
        check("login still works while approvals are locked", "200", str(s2), s2 == 200)

        # Safe mode, from the command line while the server runs.
        code, _ = cli(home, "safe-mode", "on")
        code2, status_text = cli(home, "safe-mode", "status")
        check("safe-mode on (CLI)", "ON", "ON" if "ON" in status_text else status_text.strip(), "ON" in status_text)
        code, _ = cli(home, "safe-mode", "off")
        code, status_text = cli(home, "safe-mode", "status")
        check("safe-mode off (CLI)", "off", "off" if "off." in status_text else status_text.strip(), "off." in status_text)

        # Policy command line.
        code, text = cli(home, "policy", "check", "--user", "Asha")
        check("policy check, no file", "exit 0, no extra rules", f"exit {code}", code == 0)
        code, text = cli(home, "policy", "explain", "--user", "Asha")
        check("policy explain", "prints rules", "rules printed" if text.strip() else "empty", bool(text.strip()))

        # Revoke, then the key is refused at once.
        code, text = cli(home, "device", "revoke", ids["Ben"])
        s, _ = http_call("GET", "/api/v1/status", device=devices["Ben"], token=None)
        check("revoked device key", "401", str(s), s == 401)

        # Restart the server: the active devices are still counted.
        server.terminate()
        server.wait(timeout=15)
        server = subprocess.Popen([sys.executable, "-m", "mahiki", "serve", "--port", str(PORT)], cwd=REPO,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        wait_for(lambda: http_call("GET", "/api/v1/health")[0] == 200)
        _, login = http_call("POST", "/api/v1/login", {"name": "Asha", "key": keys["Asha"]}, device=devices["Asha"])
        s, body = http_call("GET", "/api/v1/status", device=devices["Asha"], token=login.get("token"), admin=admin_key)
        names = [d.get("name") for d in body.get("devices", [])] if s == 200 else []
        check("active devices survive a restart", "Asha's phone listed", ", ".join(names) or str(s),
              "Asha's phone" in names)

        code, text = cli(home, "doctor")
        check("doctor after the run", "no FAIL", "no FAIL" if "FAIL" not in text else "FAIL found",
              "FAIL" not in text)
        check("doctor shows the approval-lock alert", "WARN alert", "shown" if "alert: approvals locked" in text
              else "missing", "alert: approvals locked" in text)
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()

    print("| # | step | expected | got | result |")
    print("|---|---|---|---|---|")
    for i, (step, expected, got, ok) in enumerate(RESULTS, 1):
        print(f"| {i} | {step} | {expected} | {got} | {'PASS' if ok else 'FAIL'} |")
    failed = [r for r in RESULTS if not r[3]]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} steps passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
