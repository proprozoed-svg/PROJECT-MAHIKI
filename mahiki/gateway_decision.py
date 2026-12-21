"""Pure decision function for the tool gateway: allow, dry_run, ask or deny, each with a reason.

This is the spec the Rust core (rust/gateway-core) must match. It runs no tool, writes nothing and
does not change gateway.py or policy.py. Checks run in this order, and the first one that fires wins:

  1. kill switch engaged            -> deny
  2. tool not in the registry       -> deny (unknown tool)
  3. tool not on the grant          -> deny (allow-list)
  4. invalid policy                 -> tier 0 allowed, any higher tier denied
  5. policy deny_tools              -> deny
  6. no handler registered          -> deny
  7. dry run, tiers 1-3             -> dry_run (nothing is executed, no approval asked)
  8. approval needed and missing    -> ask (tier 3, require_approval, or policy ask_tools / ask_tiers)
  9. otherwise                      -> allow

A grant is a frozenset given once, when the call is decided. Nothing here can widen it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

ALLOW = "allow"
DRY_RUN = "dry_run"
ASK = "ask"
DENY = "deny"

KILL_REASON = "kill switch is engaged"
UNKNOWN_REASON = "unknown tool"
GRANT_REASON = "not on this task's allow-list"
INVALID_POLICY_REASON = "policy.json is invalid, so only reads run until it is fixed"
NO_HANDLER_REASON = "no handler registered for this tool"
NETWORK_REASON = "network tools are not enabled yet"
DRY_RUN_REASON = "dry run: nothing was executed"
TIER3_ASK_REASON = "tier 3 needs an explicit approval"
REQUIRE_ASK_REASON = "this tool needs an explicit approval for this run"
POLICY_ASK_REASON = "policy asks for your approval for this"
ALLOW_REASON = "allowed"


@dataclass(frozen=True)
class Tool:
    name: str
    tier: int  # 0 read, 1 sandbox write, 2 network or desktop action, 3 irreversible
    has_handler: bool


@dataclass(frozen=True)
class Policy:
    invalid: bool = False
    deny_tools: frozenset[str] = frozenset()
    ask_tools: frozenset[str] = frozenset()
    ask_tiers: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Decision:
    kind: str  # ALLOW, DRY_RUN, ASK or DENY
    reason: str


@dataclass(frozen=True)
class Call:
    tool: str
    grant: frozenset[str]
    policy: Policy | None = None
    kill_switch: bool = False
    dry_run: bool = False
    approved: bool = False  # an approval for this exact action already exists
    require_approval: frozenset[str] = field(default_factory=frozenset)


def decide(registry: Mapping[str, Tool], call: Call) -> Decision:
    if call.kill_switch:
        return Decision(DENY, KILL_REASON)
    tool = registry.get(call.tool)
    if tool is None:
        return Decision(DENY, UNKNOWN_REASON)
    if call.tool not in call.grant:
        return Decision(DENY, GRANT_REASON)
    policy = call.policy
    if policy is not None and policy.invalid:
        if tool.tier == 0:
            return Decision(ALLOW, ALLOW_REASON)
        return Decision(DENY, INVALID_POLICY_REASON)
    if policy is not None and call.tool in policy.deny_tools:
        return Decision(DENY, f"policy: {call.tool} is not allowed for this user")
    if not tool.has_handler:
        reason = NETWORK_REASON if tool.tier == 2 else NO_HANDLER_REASON
        return Decision(DENY, reason)
    if tool.tier >= 1 and call.dry_run:
        return Decision(DRY_RUN, DRY_RUN_REASON)
    if tool.tier == 3:
        if not call.approved:
            return Decision(ASK, TIER3_ASK_REASON)
    elif call.tool in call.require_approval:
        if not call.approved:
            return Decision(ASK, REQUIRE_ASK_REASON)
    elif policy is not None and (call.tool in policy.ask_tools or tool.tier in policy.ask_tiers):
        if not call.approved:
            return Decision(ASK, POLICY_ASK_REASON)
    return Decision(ALLOW, ALLOW_REASON)
