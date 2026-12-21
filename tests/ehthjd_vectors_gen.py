"""Generates two vector files from the REAL code on claude/project-thread-ehthjd (PR #16):

  tests/vectors/policy_file_validation.json  from mahiki/policy.py parse()  (accept/reject + exact messages)
  tests/vectors/rate_limits.json             from mahiki/limits.py RateLimits.admit() (step sequences)

Needs a tree with those files on the path:
    git clone --depth 1 --branch claude/project-thread-ehthjd <repo> /tmp/ehthjd
    PYTHONPATH=/tmp/ehthjd python3 tests/ehthjd_vectors_gen.py --out-dir tests/vectors
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import tempfile
from pathlib import Path

from mahiki.gateway import RISK_TIER
from mahiki.limits import RateLimits
from mahiki.policy import PolicyError, parse

MAX = 16_384


# ---------- policy file validation --------------------------------------------------------------

def file_cases():
    q = lambda start, end, tz: json.dumps({"version": 1, "quiet_hours": {"start": start, "end": end, "timezone": tz}})
    deep = "[" * 5000 + "]" * 5000
    big = '{"version":1,"deny_tools":["' + "a" * 17000 + '"]}'
    return [
        # accepted
        ("ok-version-only", '{"version": 1}'),
        ("ok-float-version", '{"version": 1.0}'),
        ("ok-all-rules", '{"version":1,"deny_tools":["net.fetch"],"ask_tools":["fs.write"],"ask_tiers":[2,3]}'),
        ("ok-empty-lists", '{"version":1,"deny_tools":[],"ask_tools":[],"ask_tiers":[]}'),
        ("ok-quiet-cross-midnight", q("23:00", "07:00", "Europe/London")),
        ("ok-quiet-same-day", q("09:00", "17:30", "America/New_York")),
        ("ok-quiet-utc", q("00:00", "00:01", "UTC")),
        ("ok-quiet-etc-zone", q("12:00", "13:00", "Etc/GMT+5")),
        ("ok-quiet-chatham", q("22:59", "23:00", "Pacific/Chatham")),
        ("ok-whitespace", ' \n\t{ "version" : 1 }\r\n '),
        # rejected: size, depth, syntax
        ("too-large", big),
        ("nested-8192-in-cap", "[" * 8192 + "]" * 8192),
        ("nested-8193-in-cap-too-large", "[" * 8193 + "]" * 8193),
        ("too-deep", deep),
        ("not-json-open", "{"),
        ("empty-text", ""),
        ("bom-prefix", "\ufeff" + '{"version":1}'),
        ("trailing-garbage", '{"version":1} x'),
        ("control-char-in-string", '{"version":1,"deny_tools":["a\tb"]}'),
        ("root-null", "null"),
        ("root-array", "[]"),
        ("root-number", "1"),
        # duplicate keys
        ("duplicate-top", '{"version":1,"version":1}'),
        ("duplicate-quiet", '{"version":1,"quiet_hours":{"start":"01:00","start":"02:00","end":"03:00","timezone":"UTC"}}'),
        # unknown rules, version
        ("unknown-rules-sorted", '{"version":1,"zeta":1,"alpha":2}'),
        ("unknown-beats-bad-version", '{"version":2,"zeta":1}'),
        ("version-missing", '{"deny_tools":[]}'),
        ("version-2", '{"version":2}'),
        ("version-true", '{"version":true}'),
        ("version-string", '{"version":"1"}'),
        ("version-nan", '{"version": NaN}'),
        # ask_tiers
        ("tiers-float", '{"version":1,"ask_tiers":[1.0]}'),
        ("tiers-bool", '{"version":1,"ask_tiers":[true]}'),
        ("tiers-out-of-range", '{"version":1,"ask_tiers":[4]}'),
        ("tiers-string", '{"version":1,"ask_tiers":["1"]}'),
        ("tiers-not-list", '{"version":1,"ask_tiers":2}'),
        ("tiers-null", '{"version":1,"ask_tiers":null}'),
        # quiet hours
        ("quiet-not-object", '{"version":1,"quiet_hours":[]}'),
        ("quiet-missing-zone", '{"version":1,"quiet_hours":{"start":"23:00","end":"07:00"}}'),
        ("quiet-extra-key", '{"version":1,"quiet_hours":{"start":"23:00","end":"07:00","timezone":"UTC","x":1}}'),
        ("quiet-one-digit-hour", q("7:00", "08:00", "UTC")),
        ("quiet-hour-24", q("24:00", "08:00", "UTC")),
        ("quiet-minute-60", q("08:00", "08:60", "UTC")),
        ("quiet-start-not-string", '{"version":1,"quiet_hours":{"start":2300,"end":"07:00","timezone":"UTC"}}'),
        ("quiet-start-equals-end", q("08:00", "08:00", "Europe/London")),
        ("quiet-empty-zone", q("23:00", "07:00", "")),
        ("quiet-absolute-zone", q("23:00", "07:00", "/Europe/London")),
        ("quiet-zone-dotdot", q("23:00", "07:00", "Europe/../London")),
        ("quiet-unknown-zone", q("23:00", "07:00", "Mars/Olympus")),
        ("quiet-zone-directory", q("23:00", "07:00", "Europe")),
        ("quiet-zone-not-string", '{"version":1,"quiet_hours":{"start":"23:00","end":"07:00","timezone":5}}'),
        # tool lists
        ("deny-not-list", '{"version":1,"deny_tools":"net.fetch"}'),
        ("deny-non-string", '{"version":1,"deny_tools":[1]}'),
        ("deny-unknown-sorted", '{"version":1,"deny_tools":["zz","nope"]}'),
        ("ask-unknown", '{"version":1,"ask_tools":["fs.nope"]}'),
        ("tiers-checked-before-quiet", '{"version":1,"ask_tiers":[9],"quiet_hours":[]}'),
        ("surrogate-unknown-rule", '{"version":1,"\\ud800":1}'),
        ("surrogate-unknown-rule-sorted", '{"version":1,"\\udc00":1,"\\ud800":1}'),
        ("surrogate-duplicate-key", '{"version":1,"\\ud800":1,"\\ud800":2}'),
        ("surrogate-zone", '{"version":1,"quiet_hours":{"start":"23:00","end":"07:00","timezone":"\\ud800"}}'),
        ("surrogate-zone-pair-escape", '{"version":1,"quiet_hours":{"start":"23:00","end":"07:00","timezone":"\\ud83d\\ude00"}}'),
        ("literal-backslash-zone", q("23:00", "07:00", "\\\\ud800")),
        ("surrogate-tool-unknown", '{"version":1,"deny_tools":["\\ud800"]}'),
        ("surrogate-tool-with-escape-mix", '{"version":1,"ask_tools":["a\\u0000\\ud800"]}'),
        ("quiet-checked-before-tools", '{"version":1,"quiet_hours":[],"deny_tools":["nope"]}'),
    ]


def rules_json(p):
    return {
        "deny_tools": sorted(p.deny_tools),
        "ask_tools": sorted(p.ask_tools),
        "ask_tiers": sorted(p.ask_tiers),
        "quiet": None if p.quiet is None else {
            "start": p.quiet.start, "end": p.quiet.end, "timezone": p.quiet.zone_name},
    }


def build_policy_file_vectors():
    cases = []
    for cid, text in file_cases():
        try:
            p = parse(text)
            expect = {"valid": True, "error": None, "rules": rules_json(p)}
        except PolicyError as exc:
            expect = {"valid": False, "error": str(exc), "rules": None}
        cases.append({"id": cid, "text": text, "expect": expect})
    return {
        "version": 1,
        "generated_by": "tests/ehthjd_vectors_gen.py (mahiki/policy.py parse, PR #16)",
        "max_bytes": MAX,
        "known_tools": sorted(RISK_TIER),
        "cases": cases,
    }


# ---------- rate limits: step sequences --------------------------------------------------------

def _t(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def A(tool, tier, now):
    return {"op": "admit", "tool": tool, "tier": tier, "now": now}


def SA(estimate, now):
    return {"op": "spend_admit", "estimate": estimate, "now": now}


def SS(reserve_step, actual, now):
    return {"op": "spend_settle", "reserve_step": reserve_step, "actual": actual, "now": now}


def USED(now):
    return {"op": "used", "now": now}


def limit_sequences():
    d1 = _t("2026-12-21T00:10:00Z")
    d2 = _t("2026-12-22T00:10:00Z")
    seqs = []
    seqs.append(("per-minute-default-30", [A("fs.read", 0, 1000.0 + i * 0.1) for i in range(31)]))
    seqs.append(("window-expires-after-60s", [A("fs.read", 0, 1000.0)] * 30 + [A("fs.read", 0, 1060.0)]))
    seqs.append(("window-boundary-kept", [A("fs.read", 0, 1000.0)] * 30 + [A("fs.read", 0, 1059.9)]))
    seqs.append(("net-fetch-six-per-minute", [A("net.fetch", 2, 2000.0 + i) for i in range(7)]))
    seqs.append(("refusal-does-not-extend-window",
                 [A("fs.read", 0, 0.0)] * 30 + [A("fs.read", 0, 10.0), A("fs.read", 0, 20.0), A("fs.read", 0, 60.0)]))
    seqs.append(("remote-daily-cap-50", [A("app.open", 2, d1 + i * 61.0) for i in range(60)]))
    seqs.append(("tier3-daily-total-5",
                 [A("fs.delete", 3, d1 + i * 61.0) for i in range(4)] +
                 [A("shell.run", 3, d1 + 300.0 + i * 61.0) for i in range(4)]))
    seqs.append(("tier3-refusals-not-counted",
                 [A("fs.delete", 3, d1 + i * 61.0) for i in range(5)] +
                 [A("fs.delete", 3, d1 + 400.0 + i * 61.0) for i in range(3)] +
                 [A("fs.delete", 3, d2 + 60.0)]))
    seqs.append(("day-rollover-resets-tier3",
                 [A("fs.delete", 3, d1 + i * 61.0) for i in range(5)] +
                 [A("fs.delete", 3, d2 + 61.0 * i) for i in range(3)]))
    seqs.append(("clock-back-keeps-stored-day",
                 [A("fs.delete", 3, d2 + i * 61.0) for i in range(5)] +
                 [A("fs.delete", 3, d1 + 3600.0)]))
    seqs.append(("tier1-and-tier0-do-not-count-daily",
                 [A("fs.write", 1, d1 + i * 61.0) for i in range(20)] +
                 [A("app.open", 2, d1 + 2000.0 + i * 61.0) for i in range(3)] +
                 [A("fs.delete", 3, d1 + 3000.0)]))
    seqs.append(("tiers-share-per-minute-by-tool",
                 [A("fs.read", 0, 5000.0)] * 15 + [A("screen.list_windows", 0, 5000.0)] * 15 +
                 [A("fs.read", 0, 5000.5), A("screen.list_windows", 0, 5000.5)]))
    seqs.append(("per-minute-wait-rounds-up", [A("fs.read", 0, 7000.0)] * 30 + [A("fs.read", 0, 7000.25)]))
    seqs.append(("tier2-cap-counts-only-tier2",
                 [A("net.fetch", 2, d1 + i * 61.0) for i in range(3)] +
                 [A("app.open", 2, d1 + 300.0 + i * 61.0) for i in range(3)] +
                 [A("fs.read", 0, d1 + 600.0)]))
    # Daily token cap (spend_admit / spend_settle / tokens_used_today)
    seqs.append(("tokens-cap-and-refusal-left",
                 [SA(150000, d1), SA(60000, d1 + 1), USED(d1 + 2), SS(0, 100000, d1 + 3), SA(90000, d1 + 4),
                  USED(d1 + 5), SA(10001, d1 + 6), SA(10000, d1 + 7), USED(d1 + 8)]))
    seqs.append(("tokens-exact-cap-allowed", [SA(200000, d1), SA(1, d1 + 1), USED(d1 + 2)]))
    seqs.append(("tokens-reset-next-day",
                 [SA(200000, d1), SA(1, d1 + 1), SA(1, d2), USED(d2 + 1)]))
    seqs.append(("tokens-settle-refund-same-day",
                 [SA(100000, d1), SS(0, 30000, d1 + 1), USED(d1 + 2)]))
    seqs.append(("tokens-settle-stale-day-counts-full-actual",
                 [SA(100000, d1), SA(5, d2), SS(0, 50000, d2 + 1), USED(d2 + 2)]))
    seqs.append(("tokens-admit-rollover-resets-tokens",
                 [SA(5000, d1), A("fs.read", 0, d2), USED(d2 + 1)]))
    seqs.append(("tokens-clock-back-keeps-stored-day",
                 [SA(7000, d2), SA(1000, d1), USED(d1 + 1)]))
    seqs.append(("tokens-settle-clamps-at-zero",
                 [SA(10, d1), SS(0, -5, d1 + 1), USED(d1 + 2)]))
    return seqs


def _run_steps(steps, folder):
    clock = {"now": 0.0}
    limits = RateLimits(folder, clock=lambda: clock["now"])
    reservations = {}
    expect = []
    for n, st in enumerate(steps):
        clock["now"] = st["now"]
        op = st.get("op", "admit")
        try:
            if op == "admit":
                limits.admit(st["tool"], st["tier"])
                expect.append({"allowed": True, "message": None})
            elif op == "spend_admit":
                reservations[n] = limits.spend_admit(st["estimate"])
                expect.append({"allowed": True, "message": None})
            elif op == "spend_settle":
                limits.spend_settle(reservations[st["reserve_step"]], st["actual"])
                expect.append({"allowed": True, "message": None})
            elif op == "used":
                expect.append({"allowed": True, "message": None, "value": limits.tokens_used_today()})
        except PermissionError as exc:  # LimitExceeded
            expect.append({"allowed": False, "message": str(exc)})
    return expect


def build_limit_vectors():
    cases = []
    for cid, steps in limit_sequences():
        folder = Path(tempfile.mkdtemp(prefix="limits-vec-"))
        try:
            expect = _run_steps(steps, folder)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        cases.append({"id": cid, "steps": steps, "expect": expect})
    return {
        "version": 1,
        "generated_by": "tests/ehthjd_vectors_gen.py (mahiki/limits.py, PR #16)",
        "cases": cases,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("policy_file_validation.json", build_policy_file_vectors()),
                       ("rate_limits.json", build_limit_vectors())):
        (out / name).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {out / name}")


if __name__ == "__main__":
    main()
