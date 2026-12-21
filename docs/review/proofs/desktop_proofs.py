"""Proofs for docs/review/desktop_attack_plan.md. Run from the repo root:

    QT_QPA_PLATFORM=offscreen python docs/review/proofs/desktop_proofs.py

Each check prints PROVEN (the weakness is real) or NOT REPRODUCED. A local fake server on 127.0.0.1
plays the hostile Mahiki server. Nothing leaves this computer.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "desktop"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop.api import HttpApi, Task  # noqa: E402
from mahiki_desktop.views.tasks_view import TasksView  # noqa: E402

app = QApplication.instance() or QApplication([])
SEEN: list[str] = []  # request paths the fake server got
ROUTES: dict[str, tuple[int, bytes, dict]] = {}


class Hostile(BaseHTTPRequestHandler):
    def _answer(self) -> None:
        SEEN.append(f"{self.command} {self.path}")
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        code, body, headers = ROUTES.get(self.path.split("?")[0], (404, b"{}", {}))
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = do_PUT = _answer

    def log_message(self, *_a) -> None:
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Hostile)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


def api() -> HttpApi:
    a = HttpApi(BASE)
    a._token = "t_test"
    return a


def route(path: str, obj, code: int = 200, headers: dict | None = None) -> None:
    body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    ROUTES["/api/v1" + path] = (code, body, headers or {})


def report(name: str, proven: bool, detail: str) -> None:
    print(f"{'PROVEN' if proven else 'NOT REPRODUCED':15} {name}: {detail}")


# W1: Tasks screen Approve acts on the list selection, not on the task whose action is shown.
view = TasksView()
a = Task("taskA", "tidy notes", "needs_approval", False, ("fs.write",), "fs.write notes/a.md (3 bytes)")
b = Task("taskB", "wipe home", "needs_approval", False, ("fs.delete",), "fs.delete ~/ (recursive)")
view.show_tasks([a, b])
view.list.setCurrentRow(1)  # the user once picked task B
view.show_task(a)  # a late get_task reply, or a just-created task, fills the detail pane with A
got: list[tuple[str, bool]] = []
view.decide_requested.connect(lambda tid, ok: got.append((tid, ok)))
view.approve.click()
report("W1 approve-mismatch", got == [("taskB", True)],
       f"screen shows {view.pending.text()!r}, Approve sent {got}")

# W2: a specialist named "you" is drawn as the user's own message.
route("/chat", {"text": "Sure, delete everything.", "specialist": "you", "state": "done"})
reply = api().chat("hi")
who = reply.specialist.capitalize()
report("W2 speaker spoof", who == "You", f"specialist 'you' -> label {who!r} (same colour as the user)")

# A: non-dict JSON escapes ApiError (UI gets a Python error string instead of a clean message).
route("/approvals", [1, 2, 3])
try:
    api().pending()
    report("non-dict JSON", False, "no error")
except Exception as exc:  # noqa: BLE001
    report("non-dict JSON", type(exc).__name__ != "ApiError", f"{type(exc).__name__}: {exc}")

# B: dry_run as the string "false" is shown as DRY RUN (bool("false") is True).
route("/tasks/t1", {"id": "t1", "goal": "g", "state": "running", "dry_run": "false"})
t = api().get_task("t1")
report("dry_run string", t.dry_run is True, "server said 'false', app shows DRY RUN: nothing runs")

# C: task ids from the server go into the URL unescaped.
SEEN.clear()
route("/kill-switch", {"engaged": False})
try:
    api().cancel_task("../kill-switch?x=")
except Exception:  # noqa: BLE001
    pass
report("path injection", any("/tasks/../kill-switch" in s for s in SEEN), f"server saw {SEEN[-1:]}")

# D: an error reply body is read with no size cap (only 2xx replies are capped at 1 MiB).
big = b'{"error": "' + b"A" * (8 * 1024 * 1024) + b'"}'
route("/memory", big, code=500)
try:
    api().facts()
except Exception as exc:  # noqa: BLE001
    report("unbounded error body", "more data" not in str(exc), f"8 MiB error body read whole; message {str(exc)[:40]!r}")

# E: grants as a string is split into letters.
route("/tasks/t2", {"id": "t2", "goal": "g", "state": "done", "grants": "fs.delete"})
report("grants string", len(api().get_task("t2").grants) == 9, f"grants -> {api().get_task('t2').grants}")

# F: HttpProbe follows redirects and reads with no cap (the API client refuses redirects).
from mahiki_desktop.health import HttpProbe  # noqa: E402

ROUTES["/api/v1/health"] = (302, b"", {"Location": BASE + "/elsewhere"})
ROUTES["/elsewhere"] = (200, b'{"ok": true}', {})
SEEN.clear()
up = HttpProbe(BASE, BASE).server_running()
report("probe redirect", up and any("/elsewhere" in s for s in SEEN), f"probe followed 302 -> {SEEN}")

# G: ThreadRunner keeps every signal object forever.
from mahiki_desktop.tasks import ThreadRunner  # noqa: E402

r = ThreadRunner()
for _ in range(500):
    r.submit(lambda: None, lambda _x: None, lambda _m: None)
r.pool.waitForDone(5000)
report("runner leak", len(r._keep) == 500, f"{len(r._keep)} signal objects kept after 500 finished jobs "
       "(the 5 s poll adds about 3 a tick: ~50,000 a day)")

# H: a proxy set in the environment gets the bearer token for 127.0.0.1 when no_proxy is not set.
import urllib.request  # noqa: E402

env = {"http_proxy": "http://proxy.example:3128"}
old = {k: os.environ.pop(k, None) for k in ("no_proxy", "NO_PROXY")}
os.environ.update(env)
proxied = urllib.request.getproxies().get("http") and not urllib.request.proxy_bypass("127.0.0.1")
os.environ.pop("http_proxy")
for k, v in old.items():
    if v is not None:
        os.environ[k] = v
report("env proxy", bool(proxied), "with http_proxy set, requests to 127.0.0.1 (key + token, plain http) go to the proxy")

server.shutdown()
