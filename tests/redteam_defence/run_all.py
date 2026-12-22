"""Run the intrusion-defence red team, one process per group, and print one line per attack.

    python tests/redteam_defence/run_all.py                 # everything
    python tests/redteam_defence/run_all.py G01 H03         # only these
    python tests/redteam_defence/run_all.py --json out.json
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


# Still true, but accepted by the project coordinator on 2026-12-22: a log that cannot be checked pauses sign-in, and
# the owner recovers with `python -m mahiki quarantine-auth-log`. Shown as ACCEPT, never as PASS. This holds only while
# that recovery works, which group T checks.
# B01 is a flood that only something in front of the server can stop, so it counts as a known limit too (docs/SECURITY.md).
ACCEPTED = {"S01", "S03", "S04", "S05", "B01"}


def run_group(name: str, only: set[str]) -> list[dict]:
    from common import PROBES
    importlib.import_module(name)
    rows = []
    for pid, severity, title, fn in PROBES:
        if only and pid not in only:
            continue
        try:
            fn()
            verdict, proof = "PASS", ""
        except AssertionError as exc:
            verdict, proof = "ACCEPT" if pid in ACCEPTED else "FAIL", str(exc)[:300]
        except Exception as exc:
            verdict, proof = "ERROR", f"{type(exc).__name__}: {exc}"[:300]
        rows.append({"id": pid, "severity": severity, "title": title, "verdict": verdict, "proof": proof})
    return rows


def main(argv: list[str]) -> int:
    out = None
    if "--json" in argv:
        at = argv.index("--json")
        out = argv[at + 1]
        argv = argv[:at] + argv[at + 2:]
    if argv[:1] == ["--group"]:
        rows = run_group(argv[1], set(argv[2:]))
        sys.stdout.write("\n@@" + json.dumps(rows))
        sys.stdout.flush()
        os._exit(0)  # daemon server threads must not hold the process open
    groups = sorted(p.stem for p in HERE.glob("atk_*.py"))
    procs = [(g, subprocess.Popen([sys.executable, __file__, "--group", g, *argv], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)) for g in groups]
    rows = []
    for group, proc in procs:
        stdout, stderr = proc.communicate(timeout=300)
        if "\n@@" not in stdout:
            rows.append({"id": group, "severity": "?", "title": "group crashed", "verdict": "ERROR", "proof": stderr[-300:]})
            continue
        rows += json.loads(stdout.rsplit("\n@@", 1)[1])
    for r in rows:
        print(f"{r['verdict']:6}  {r['id']}  {r['severity']:6}  {r['title']}" + (f"\n         {r['proof']}" if r["proof"] else ""))
    open_ = [r for r in rows if r["verdict"] not in ("PASS", "ACCEPT")]
    accepted = sum(r["verdict"] == "ACCEPT" for r in rows)
    count = {s: sum(r["severity"] == s for r in open_) for s in ("High", "Medium", "Low")}
    print(f"\n{len(rows)} attacks: {len(rows) - len(open_) - accepted} pass, {accepted} accepted, {len(open_)} not safe {count}")
    if out:
        Path(out).write_text(json.dumps(rows, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
