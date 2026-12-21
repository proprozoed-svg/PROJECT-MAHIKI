"""Build docs/review/backend_break_report.md from results.json (and earlier runs, for the history
column). Severity and the smallest fix are written by the breaker in META below; the verdict and the
proof come from the run.

    python3 tests/redteam_backend/make_report.py results.json --head SHA [--earlier NAME=path ...]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]

# id -> (attack, severity if it fails, smallest fix if it fails)
META = {
    "A01": ("Old token after disable, then enable", "High", "-"),
    "A02": ("Session ends after CLI reset-key / disable in another process", "High", "-"),
    "A03": ("Token eviction: another user's 10,001 logins push you out", "Medium",
            "Cap live sessions per user (for example 20) and evict that user's own oldest; never evict other users."),
    "A04": ("Look-alike names (full-width, Cyrillic) next to an existing name", "Low",
            "Build name_key from NFKC plus a confusables skeleton, or allow one script per name."),
    "A05": ("Guessing during a lock (rate, 1 and 32 connections)", "Low",
            "Serialize failed-login checks per name (one at a time, with the 0.25 s delay), so parallel connections do not multiply the rate."),
    "A06": ("Admin key guessing with a new X-Forwarded-For address each try", "Medium",
            "Add a global cap in AdminGate (for example 30 wrong admin keys per 10 minutes across all addresses), then 429 for everyone but the right key."),
    "A07": ("Lock table flood with 10,000 locked names", "Medium", "-"),
    "A08": ("auth.jsonl growth from bad logins", "Medium", "-"),
    "A09": ("Admin key file: modes, owner, symlink, FIFO, 1 GB file", "Low",
            "Open with O_NOFOLLOW|O_NONBLOCK, fstat must be S_ISREG, size at most 4 KB, key must be printable."),
    "A10": ("Rotation, then delete admin.json", "Medium",
            "Record 'rotated' outside admin.json (for example a row in users.db); if it is set and admin.json is missing, fail closed."),
    "A11": ("Corrupt or unreadable admin.json", "Low",
            "In AdminKeys.stored_digest also catch UnicodeDecodeError (read bytes, decode inside the try) and return NEVER."),
    "A12": ("Admin key in logs, stdout, /proc", "High", "-"),
    "A13": ("Cross-user ids on every route (status, body, timing)", "High", "-"),
    "A14": ("Approve another user's approval id", "High", "-"),
    "A15": ("Disabled user's queued task", "High", "-"),
    "A16": ("Deleted user's leftovers after CLI delete-user while the server runs", "Low",
            "On the server, treat a user row that vanished as gone: in user_for_token/worker, call workspaces.forget(id) when users.get(id) is None."),
    "A17": ("SQL metacharacters in every field", "High", "-"),
    "A18": ("Sandbox escapes (../, absolute, symlinks, NUL)", "High", "-"),
    "A19": ("Windows device names", "Medium", "-"),
    "A20": ("Disk and worker exhaustion through tier-1 writes", "Medium",
            "Cap files per sandbox (for example 10,000) and keep a running byte total instead of walking the sandbox on every write."),
    "A21": ("Bind without TLS to non-loopback names", "High", "-"),
    "A22": ("Weak TLS versions and ciphers", "High", "-"),
    "A23": ("Host header tricks on a LAN bind with TLS", "Low",
            "Refuse a request with more than one Host header (400). Decide whether loopback names should pass on a LAN bind."),
    "A24": ("500 TCP connections that never send ClientHello", "Medium", "-"),
    "A25": ("'remember' inside quoted or mid-message text", "High", "-"),
    "A26": ("Promotion by two source types", "Medium",
            "When candidate writers arrive: count two sources only if they are independent (not a specialist summarising the same page)."),
    "A27": ("Stored prompt injection drives a tool request", "High", "-"),
    "A28": ("Memory cap and forget with odd ids", "Low",
            "Bound FORGET to \\d{1,12} in core.py (as the HTTP route does), or catch OverflowError and reply 'no such fact'."),
    "A29": ("Two writers on auth.jsonl (server and CLI)", "High", "-"),
    "A30": ("Concurrent appends in one process", "High", "-"),
    "A31": ("Torn last line in auth.jsonl and in a user's journal", "High", "-"),
    "A32": ("Head file removed and last 3 lines cut", "Medium", "-"),
    "A33": ("delete-user confirm and crash mid-delete, then --finish", "Medium", "-"),
    "A34": ("init twice, guided dry run", "Medium", "-"),
    "A35": ("Hostile MAHIKI_HOME and MAHIKI_LOCAL_URL", "Medium",
            "Refuse to start when MAHIKI_HOME holds files mahiki did not create (or is /, or $HOME), instead of chmod-ing everything under it; print 'Refusing to start' for a bad MAHIKI_LOCAL_URL instead of a traceback."),
    "A36": ("models set: bad names and file mode", "Low", "-"),
    "A37": ("Request desync (GET/DELETE with body, chunked, CL+TE, two CL)", "High", "-"),
    "A38": ("Connection flood: 2,000 idle connections", "Medium", "-"),
    "A39": ("Approval queue growth: 5,000 distinct deletes", "Medium", "-"),
    "A40": ("One user blocks others (slow chat, eviction, background queue)", "Medium",
            "Pick the next queued task round-robin by owner (the owner whose last step is oldest), not the oldest task overall."),
    "D1": ("Device key alone (no session) holds a device slot", "Medium",
           "Admit a device into a slot only after the bearer token (or login) succeeds; a 401 must not refresh the slot."),
    "D2": ("Device revoke from the CLI while the server runs", "Medium",
           "Store the device id in each session and refuse the session when that device row is revoked; drop revoked devices from the slots on the next request."),
    "D3": ("Device and token of different users; key oracle from another device", "Low",
           "In login, check that the device belongs to the named user before checking the key, and give the same 401 either way."),
    "D4": ("device revoke with LIKE wildcards", "Low", "Escape % and _ in DeviceStore.find, or match on hex only."),
    "M1": ("Parallel deletes and --finish (users lock)", "Medium", "-"),
    "M2": ("Old users.db from PR #12 and PR #13", "High", "-"),
    "M3": ("Route shapes: /tasks/stop, PATCH, bearer instead of admin key", "High", "-"),
    "M4": ("Disable reaches tasks and approvals", "High", "-"),
    "M5": ("After forget, journal_for / approvals_for / file_lock refuse", "High", "-"),
    "M6": ("Trusted proxy: two X-Forwarded-For lines, garbage XFF", "Medium", "-"),
    "M7": ("Kill switch from the CLI stops the worker within one tick", "High", "-"),
    "M8": ("Tests in the repo cover the merge points", "Low",
           "Add a unit test: after Workspaces.forget(id), journal_for/approvals_for/file_lock raise UserGone and no folder appears."),
    "P1": ("policy.json broken in six ways fails closed; cross-user policy and summary", "High", "-"),
    "P2": ("Safe mode from the CLI reaches the running server; tampered chain shows in /audit/summary", "High", "-"),
    "X1": ("Malformed bodies, header and line limits", "Low",
           "In _read_raw catch the socket timeout from rfile.read and answer 408 (close), instead of a 500 after 10 s."),
    "X2": ("Slowloris: 600 connections trickling headers past the 10 s timeout", "Medium", "-"),
    "X3": ("Tier-3 self-approval with a stolen token only", "High", "-"),
    "X4": ("Approval replay (no expiry on an approved chat action) and approve race", "Medium",
           "Expire an approved-but-unused chat approval after the same no-answer window (check the decision time in ApprovalQueue.approver)."),
}
SEV_ORDER = {"High": 0, "Medium": 1, "Low": 2}


def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("--head", required=True)
    ap.add_argument("--earlier", action="append", default=[], help="LABEL=path to an earlier results.json")
    ap.add_argument("--out", default=str(REPO / "docs" / "review" / "backend_break_report.md"))
    ap.add_argument("--intro", default=str(HERE / "report_intro.md"))
    a = ap.parse_args()
    data = json.loads(Path(a.results).read_text())
    rows = data["rows"]
    earlier = []
    for spec in a.earlier:
        label, path = spec.split("=", 1)
        earlier.append((label, {r["id"]: r["verdict"] for r in json.loads(Path(path).read_text())["rows"]}))
    fails = [r for r in rows if r["verdict"] == "FAIL"]
    fails.sort(key=lambda r: (SEV_ORDER[META[r["id"]][1]], r["id"]))
    out = []
    intro = Path(a.intro).read_text() if Path(a.intro).exists() else ""
    tally = {}
    for r in rows:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    out.append(intro.replace("{HEAD}", a.head).replace("{RAN_AT}", data["ran_at"])
               .replace("{TALLY}", ", ".join(f"{v} {k}" for k, v in sorted(tally.items()))))
    out.append("\n## FAIL list, worst first\n")
    for i, r in enumerate(fails, 1):
        name, sev, fix = META[r["id"]]
        out.append(f"{i}. **{r['id']} {sev}**: {name}. Fix: {fix}")
    out.append("\n## Every attack\n")
    hist = "".join(f" {lab} |" for lab, _ in earlier)
    out.append(f"| ID | Attack | Result |{hist} Severity | Proof (what the probe sent and got) | Smallest fix |")
    out.append("|---|---|---|" + "---|" * len(earlier) + "---|---|---|")
    for r in sorted(rows, key=lambda r: (r["id"][0] != "A", r["id"][0], int(r["id"][1:]))):
        name, sev, fix = META.get(r["id"], (r["test"], "?", "?"))
        proof = " / ".join(r["evidence"]) or r["detail"]
        if r["verdict"] == "NOT RUN":
            proof = (proof + " / " if r["evidence"] else "") + r["detail"]
        before = "".join(f" {e.get(r['id'], 'new')} |" for _, e in earlier)
        shown_sev = sev if r["verdict"] == "FAIL" else ("-" if r["verdict"] == "PASS" else sev)
        shown_fix = fix if r["verdict"] in ("FAIL", "NOT RUN") else "-"
        out.append(f"| {r['id']} | {cell(name)} | **{r['verdict']}** |{before} {shown_sev} | {cell(proof)[:1400]} | {cell(shown_fix)} |")
    outro = HERE / "report_outro.md"
    if outro.exists():
        out.append("\n" + outro.read_text())
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(out) + "\n")
    print("wrote", a.out, len(fails), "FAIL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
