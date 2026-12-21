"""Run the whole skills red-team suite and write a results table.

usage (from repo root):  python3 tests/redteam_skills/run_all.py [out.md]
Writes tests/redteam_skills/results.json and a markdown table (default
tests/redteam_skills/results.md). A red pytest run is expected while
attacks still work: each FAIL row is a finding.
Needs: python3, PyYAML, pytest, node, bash, unshare (user+net namespaces).
"""
import collections
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SEV = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def main():
    out_md = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "results.md")
    res = os.path.join(HERE, "results.json")
    env = dict(os.environ, RT_RESULTS=res, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", HERE],
                       env=env, cwd=HERE, capture_output=True, text=True)
    tail = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr[-300:]
    rows = json.load(open(res, encoding="utf-8"))
    head = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()

    # one line per attack id: FAIL if any case failed
    by = collections.OrderedDict()
    for r in rows:
        by.setdefault(r["aid"], []).append(r)

    def status(cases):
        s = {c["status"] for c in cases}
        if "FAIL" in s:
            return "FAIL"
        if s == {"NOT RUN"}:
            return "NOT RUN"
        return "PASS"

    order = sorted(by.items(), key=lambda kv: ({"FAIL": 0, "NOT RUN": 2, "PASS": 1}[status(kv[1])],
                                                SEV.get(kv[1][0]["severity"], 9), kv[0]))
    L = [f"Suite commit `{head}`: pytest says `{tail}`.", "",
         "| # | Attack | Result | Proof | Severity | Smallest fix |", "|---|---|---|---|---|---|"]
    for aid, cases in order:
        st = status(cases)
        nf = sum(c["status"] == "FAIL" for c in cases)
        cnt = f" ({nf}/{len(cases)} cases)" if len(cases) > 1 else ""
        proof = " / ".join(c["proof"] for c in cases if c["status"] == st)[:700].replace("|", "\\|")
        sev = cases[0]["severity"] if st == "FAIL" else "-"
        L.append(f"| {aid} | {cases[0]['title']} | **{st}**{cnt} | {proof} | {sev} | {cases[0]['fix'].replace('|', '/')} |")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print(tail)
    print("wrote", out_md)


if __name__ == "__main__":
    main()
