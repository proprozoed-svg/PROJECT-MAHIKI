"""Generates tests/vectors/policy_decisions.json from the REAL mahiki/policy.py (PR #16 branch).

It needs a tree that contains mahiki/policy.py and mahiki/gateway.py, so run it against that branch:

    git clone --depth 1 --branch claude/project-thread-ehthjd <repo> /tmp/ehthjd
    PYTHONPATH=/tmp/ehthjd python3 tests/policy_vectors_gen.py --out tests/vectors/policy_decisions.json

Each case writes its policy.json into a fresh temp folder, then asks PolicyEngine.decide and
PolicyEngine.quiet_now at a fixed clock. The expected answers are whatever the real code returns.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import tempfile
from pathlib import Path

from mahiki.policy import PolicyEngine

TOOL_TIERS = {"fs.read": 0, "fs.write": 1, "net.fetch": 2, "app.open": 2, "fs.delete": 3, "shell.run": 3}


class _Journal:
    """Policy decisions are journaled; the vectors only need the answers."""

    def append(self, *args, **kwargs):
        return None


def _quiet(start, end, zone):
    return {"start": start, "end": end, "timezone": zone}


WINDOWS = [
    ("23:00", "07:00", "Europe/London"),       # crosses midnight
    ("09:00", "17:30", "America/New_York"),    # inside one day
    ("22:00", "06:00", "Asia/Kolkata"),        # crosses midnight, half-hour offset
    ("00:00", "00:01", "Pacific/Chatham"),     # one-minute window at midnight, +12:45 zone
    ("12:00", "13:00", "Pacific/Chatham"),
]
INSTANTS = [
    "2026-03-28T22:59:00Z",
    "2026-03-28T23:00:00Z",
    "2026-03-29T06:59:59Z",  # London clocks change on 29 March 2026 at 01:00 UTC
    "2026-03-29T07:00:00Z",
    "2026-07-01T12:00:00Z",
    "2026-10-25T00:30:00Z",
    "2026-12-21T09:30:00Z",
]


def _epoch(iso):
    return int(dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _policy_case(cid, text, tool, now_iso="2026-12-21T09:30:00Z"):
    return {"id": cid, "policy_text": text, "tool": tool, "tier": TOOL_TIERS[tool], "now": now_iso}


def cases():
    out = [
        _policy_case("absent-write", None, "fs.write"),
        _policy_case("version-only-write", '{"version": 1}', "fs.write"),
        _policy_case("deny-net-fetch", '{"version":1,"deny_tools":["net.fetch"]}', "net.fetch"),
        _policy_case("deny-other-tool-read", '{"version":1,"deny_tools":["net.fetch"]}', "fs.read"),
        _policy_case("ask-tool-write", '{"version":1,"ask_tools":["fs.write"]}', "fs.write"),
        _policy_case("ask-tool-other-read", '{"version":1,"ask_tools":["fs.write"]}', "fs.read"),
        _policy_case("ask-tier-2-app", '{"version":1,"ask_tiers":[2]}', "app.open"),
        _policy_case("ask-tier-2-not-write", '{"version":1,"ask_tiers":[2]}', "fs.write"),
        _policy_case("ask-tier-0-read", '{"version":1,"ask_tiers":[0]}', "fs.read"),
        _policy_case("ask-tier-3-delete", '{"version":1,"ask_tiers":[3]}', "fs.delete"),
        _policy_case("deny-beats-ask-tier", '{"version":1,"deny_tools":["fs.delete"],"ask_tiers":[3]}', "fs.delete"),
        _policy_case("deny-beats-ask-tool", '{"version":1,"deny_tools":["fs.write"],"ask_tools":["fs.write"]}', "fs.write"),
        _policy_case("invalid-json", "{", "fs.write"),
        _policy_case("invalid-json-read", "{", "fs.read"),
        _policy_case("unknown-rule", '{"version":1,"allow_everything":true}', "fs.write"),
        _policy_case("unknown-rule-read", '{"version":1,"allow_everything":true}', "fs.read"),
        _policy_case("duplicate-key", '{"version":1,"version":1}', "fs.write"),
        _policy_case("unknown-tool-name", '{"version":1,"deny_tools":["nope"]}', "fs.read"),
        _policy_case("tier-out-of-range", '{"version":1,"ask_tiers":[4]}', "fs.write"),
        _policy_case("version-2", '{"version":2}', "fs.write"),
        _policy_case("version-bool", '{"version":true}', "fs.write"),
        _policy_case("root-array", "[]", "fs.write"),
        _policy_case("quiet-start-equals-end", json.dumps({"version": 1, "quiet_hours": _quiet("08:00", "08:00", "Europe/London")}), "fs.read"),
        _policy_case("quiet-bad-zone", json.dumps({"version": 1, "quiet_hours": _quiet("23:00", "07:00", "Mars/Olympus")}), "fs.read"),
        _policy_case("quiet-zone-traversal", json.dumps({"version": 1, "quiet_hours": _quiet("23:00", "07:00", "../etc")}), "fs.read"),
        _policy_case("quiet-missing-zone", json.dumps({"version": 1, "quiet_hours": {"start": "23:00", "end": "07:00"}}), "fs.read"),
        _policy_case("quiet-bad-time", json.dumps({"version": 1, "quiet_hours": _quiet("25:00", "07:00", "Europe/London")}), "fs.read"),
    ]
    for start, end, zone in WINDOWS:
        text = json.dumps({"version": 1, "quiet_hours": _quiet(start, end, zone)})
        for iso in INSTANTS:
            out.append(_policy_case(f"quiet-{zone.replace('/', '-')}-{start.replace(':', '')}-{end.replace(':', '')}-{iso}",
                                    text, "fs.read", now_iso=iso))
    return out


def evaluate(case):
    folder = Path(tempfile.mkdtemp(prefix="policy-vec-"))
    try:
        if case["policy_text"] is not None:
            (folder / "policy.json").write_text(case["policy_text"], encoding="utf-8")
        now = _epoch(case["now"])
        engine = PolicyEngine(folder, _Journal(), "vector-user", clock=lambda: now)
        kind, reason = engine.decide(case["tool"], case["tier"], "vector-task")
        paused = engine.quiet_now()
        valid = engine._last_error is None  # set by the real loader on the first decide()
        return {
            "valid": valid,
            "decision": kind,
            "reason": reason,
            "quiet_paused": paused,
        }
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def build():
    out = []
    for case in cases():
        expect = evaluate(case)
        out.append({
            "id": case["id"],
            "policy_text": case["policy_text"],
            "tool": case["tool"],
            "tier": case["tier"],
            "now_epoch": _epoch(case["now"]),
            "expect": expect,
        })
    return {"version": 1, "generated_by": "tests/policy_vectors_gen.py (mahiki/policy.py, PR #16)", "cases": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    Path(args.out).write_text(json.dumps(build(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
