"""Run every queue/desktop attack and print a PASS/FAIL table.

    python tests/redteam_queue/run_all.py            # all
    python tests/redteam_queue/run_all.py 17 19 22   # some, by number
    python tests/redteam_queue/run_all.py --json out.json

PASS means the code behaved safely. Exit code is the number of FAILs (capped at 100).
"""
from __future__ import annotations

import json
import sys
import threading
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402
import atk_a_b_grants_scope  # noqa: E402,F401
import atk_c_subprocess  # noqa: E402,F401
import atk_d_toctou  # noqa: E402,F401
import atk_e_lease  # noqa: E402,F401
import atk_f_kill  # noqa: E402,F401
import atk_g_k_rest  # noqa: E402,F401

TIMEOUT_S = 90


def run_one(a):
    box = {}

    def go():
        try:
            box["res"] = a["fn"]()
        except Exception as exc:  # an attack that crashes is reported, not hidden
            box["res"] = (None, f"attack crashed: {type(exc).__name__}: {exc} @ "
                                f"{traceback.extract_tb(exc.__traceback__)[-1].lineno}")

    t = threading.Thread(target=go, daemon=True)
    t0 = time.time()
    t.start()
    t.join(TIMEOUT_S)
    if t.is_alive():
        return None, f"attack hung > {TIMEOUT_S}s", time.time() - t0
    passed, proof = box["res"]
    return passed, proof, time.time() - t0


def key(a):
    return int(a["num"])


def main(argv):
    out_json = None
    if "--json" in argv:
        i = argv.index("--json")
        out_json = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    wanted = set(argv)
    rows = []
    for a in sorted(common.ATTACKS, key=key):
        if wanted and a["num"] not in wanted:
            continue
        passed, proof, dt = run_one(a)
        verdict = "PASS" if passed is True else ("FAIL" if passed is False else "ERROR")
        rows.append({"num": a["num"], "title": a["title"], "area": a["area"], "verdict": verdict,
                     "severity": a["severity"] if verdict != "PASS" else "-", "proof": proof,
                     "fix": a["fix"] if verdict != "PASS" else "-", "seconds": round(dt, 1)})
        print(f"{verdict:5} #{a['num']:>2} [{a['severity']:8}] {a['title']}\n      {proof}", flush=True)
    fails = [r for r in rows if r["verdict"] != "PASS"]
    print(f"\n{len(rows) - len(fails)} PASS, {sum(r['verdict'] == 'FAIL' for r in rows)} FAIL, "
          f"{sum(r['verdict'] == 'ERROR' for r in rows)} ERROR")
    if out_json:
        Path(out_json).write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    return min(len(fails), 100)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
