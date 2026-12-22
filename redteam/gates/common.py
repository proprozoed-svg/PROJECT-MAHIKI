"""Tiny probe runner. A probe returns "" when the attack is stopped, or a sentence saying what got through.

Every probe runs in its own process with a time limit, so a hang or crash counts as a result.
Synthetic data only.
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import subprocess
import sys
from pathlib import Path

LIMIT = 20  # seconds per probe

PROBES: dict[str, tuple[str, str, object]] = {}


def probe(pid: str, severity: str, title: str):
    def add(fn):
        PROBES[pid] = (severity, title, fn)
        return fn
    return add


def _run(script: str, target: str, pid: str) -> tuple[str, str]:
    try:
        r = subprocess.run([sys.executable, script, target, "--one", pid],
                           capture_output=True, text=True, timeout=LIMIT)
    except subprocess.TimeoutExpired:
        return "OPEN", f"no answer after {LIMIT} s"
    for line in r.stdout.splitlines():
        if line.startswith("RESULT "):
            msg = line[7:]
            return ("OPEN", msg) if msg else ("stopped", "")
    tail = (r.stderr.strip().splitlines() or ["no output"])[-1]
    return "ERROR", f"exit {r.returncode}: {tail[:160]}"


def main(script: str) -> int:
    target = str(Path(sys.argv[1]).resolve())
    if "--one" in sys.argv:
        msg = PROBES[sys.argv[sys.argv.index("--one") + 1]][2]() or ""
        print("RESULT " + ascii(msg)[1:-1], flush=True)
        os._exit(0)  # worker threads left hanging by a probe must not keep the process alive
    ids = sys.argv[2:] or list(PROBES)
    with cf.ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda i: _run(script, target, i), ids))
    bad = 0
    for pid, (state, msg) in zip(ids, results):
        sev, title, _ = PROBES[pid]
        bad += state != "stopped"
        print(f"{pid} {state:8}{sev:7} {title}" + (f"\n     {msg}" if msg else ""))
    print(f"{bad} open of {len(ids)}")
    return 1 if bad else 0
