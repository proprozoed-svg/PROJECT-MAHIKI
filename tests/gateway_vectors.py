"""Builds the shared conformance vectors for the gateway decision (Python and Rust must agree).

Run from the repo root to regenerate the file:
    python3 -m tests.gateway_vectors
The expected answers come from mahiki.gateway_decision.decide, so the JSON is generated from the Python code.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from mahiki.gateway_decision import Call, Policy, Tool, decide

VECTOR_FILE = Path(__file__).resolve().parent / "vectors" / "gateway_decisions.json"

# Registry at the time of the decision. has_handler mirrors what gateway.py would have wired up.
REGISTRY = {
    "fs.read": {"tier": 0, "handler": True},
    "screen.list_windows": {"tier": 0, "handler": True},
    "fs.write": {"tier": 1, "handler": True},
    "net.fetch": {"tier": 2, "handler": False},
    "app.open": {"tier": 2, "handler": True},
    "mcp.echo": {"tier": 2, "handler": True},  # registered later, like an MCP tool
    "shell.run": {"tier": 3, "handler": False},
    "fs.delete": {"tier": 3, "handler": True},
    "pkg.install": {"tier": 3, "handler": False},
    "email.send": {"tier": 3, "handler": False},
    "secret.read": {"tier": 3, "handler": False},
}

INVALID = {"invalid": True}


def _case(cid, tool, *, grant=None, policy=None, kill=False, dry=False, approved=False, require=()):
    """One input. The expected answer is filled in by build(), from decide()."""
    if grant is None:
        grant = [tool]
    return {
        "id": cid,
        "tool": tool,
        "grant": sorted(grant),
        "policy": policy,
        "kill_switch": kill,
        "dry_run": dry,
        "approved": approved,
        "require_approval": sorted(require),
    }


def cases_spec():
    """The inputs. Each case's expected answer is computed by build() from the Python decision function."""
    return [
        _case("read-granted", "fs.read"),
        _case("read-not-granted", "fs.read", grant=["fs.write"]),
        _case("empty-grant", "fs.read", grant=[]),
        _case("unknown-tool", "shell.exec", grant=["shell.exec"]),
        _case("kill-switch-read", "fs.read", kill=True),
        _case("kill-switch-beats-dry-run", "fs.write", kill=True, dry=True),
        _case("write-granted", "fs.write"),
        _case("write-dry-run", "fs.write", dry=True),
        _case("read-dry-run-still-allowed", "fs.read", dry=True),
        _case("screen-list-read", "screen.list_windows"),
        _case("net-no-handler", "net.fetch"),
        _case("app-open-granted", "app.open"),
        _case("app-open-dry-run", "app.open", dry=True),
        _case("app-open-require-approval", "app.open", require=["app.open"]),
        _case("app-open-require-approved", "app.open", require=["app.open"], approved=True),
        _case("app-open-require-dry-run", "app.open", require=["app.open"], dry=True),
        _case("registered-tool-allowed", "mcp.echo"),
        _case("delete-needs-approval", "fs.delete"),
        _case("delete-approved", "fs.delete", approved=True),
        _case("delete-dry-run", "fs.delete", dry=True),
        _case("shell-no-handler", "shell.run"),
        _case("shell-no-handler-approved", "shell.run", approved=True),
        _case("secret-no-handler-approved", "secret.read", approved=True),
        _case("read-approved-not-needed", "fs.read", approved=True),
        _case("tier3-dry-run-approved", "fs.delete", approved=True, dry=True),
        _case("policy-deny-write", "fs.write", policy={"deny_tools": ["fs.write"]}),
        _case("policy-deny-beats-approval", "fs.delete", policy={"deny_tools": ["fs.delete"]},
              approved=True),
        _case("policy-deny-beats-dry-run", "fs.write", policy={"deny_tools": ["fs.write"]}, dry=True),
        _case("policy-deny-after-allow-list", "fs.write", grant=["fs.read"],
              policy={"deny_tools": ["fs.write"]}),
        _case("policy-ask-tool", "fs.write", policy={"ask_tools": ["fs.write"]}),
        _case("policy-ask-tool-approved", "fs.write", policy={"ask_tools": ["fs.write"]}, approved=True),
        _case("policy-ask-tier-1", "fs.write", policy={"ask_tiers": [1]}),
        _case("policy-ask-tier-2", "app.open", policy={"ask_tiers": [2]}),
        _case("policy-ask-tier-2-dry-run", "app.open", policy={"ask_tiers": [2]}, dry=True),
        _case("policy-ask-tier-0-read", "fs.read", policy={"ask_tiers": [0]}),
        _case("policy-ask-tier-3-approved", "fs.delete", policy={"ask_tiers": [3]}, approved=True),
        _case("policy-empty-allows", "fs.write", policy={}),
        _case("invalid-policy-read", "fs.read", policy=INVALID),
        _case("invalid-policy-write", "fs.write", policy=INVALID),
        _case("invalid-policy-delete-approved", "fs.delete", policy=INVALID, approved=True),
        _case("invalid-policy-kill-read", "fs.read", policy=INVALID, kill=True),
        _case("invalid-policy-read-not-granted", "fs.read", grant=["fs.write"], policy=INVALID),
    ]


def _policy_from_json(data):
    if data is None:
        return None
    if data.get("invalid"):
        return Policy(invalid=True)
    return Policy(
        invalid=False,
        deny_tools=frozenset(data.get("deny_tools", [])),
        ask_tools=frozenset(data.get("ask_tools", [])),
        ask_tiers=frozenset(data.get("ask_tiers", [])),
    )


def registry_from_json(data):
    return {name: Tool(name, spec["tier"], spec["handler"]) for name, spec in data.items()}


def call_from_json(case):
    return Call(
        tool=case["tool"],
        grant=frozenset(case["grant"]),
        policy=_policy_from_json(case["policy"]),
        kill_switch=case["kill_switch"],
        dry_run=case["dry_run"],
        approved=case["approved"],
        require_approval=frozenset(case["require_approval"]),
    )


def build():
    registry = registry_from_json(REGISTRY)
    cases = []
    for raw in cases_spec():
        policy = raw["policy"]
        if policy is not None and not policy.get("invalid"):
            # Shape check only: policy.py (the real validator) is not on this branch.
            assert set(policy) <= {"deny_tools", "ask_tools", "ask_tiers"}, policy
            assert all(t in REGISTRY for k in ("deny_tools", "ask_tools") for t in policy.get(k, [])), policy
            assert all(t in (0, 1, 2, 3) for t in policy.get("ask_tiers", [])), policy
        result = decide(registry, call_from_json(raw))
        raw["expect"] = {"decision": result.kind, "reason": result.reason}
        cases.append(raw)
    return {"version": 1, "generated_by": "tests/gateway_vectors.py", "registry": REGISTRY, "cases": cases}


def render() -> str:
    return json.dumps(build(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    text = render()
    if "--check" in sys.argv:
        if VECTOR_FILE.read_text(encoding="utf-8") != text:
            print("vector file is stale; run: python3 -m tests.gateway_vectors", file=sys.stderr)
            sys.exit(1)
        print("vectors up to date")
    else:
        VECTOR_FILE.parent.mkdir(parents=True, exist_ok=True)
        VECTOR_FILE.write_text(text, encoding="utf-8")
        print(f"wrote {VECTOR_FILE}")
