"""Plain-language audit summary for one user. Read-only.

Reads only the user's own files: journal.jsonl (chain check, chat turns, chat approvals), audit.jsonl
(tools used, refused calls, remote hosts, limit refusals, cloud calls). Background approvals come from the
caller, who reads them from the user's own background tasks. Message text, prompts, bodies and keys are
never in these files, and this reader only counts names: tools, hosts, reasons and event kinds.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

from .chainlog import verify_log as verify_audit_chain
from .journal import verify

MAX_HOSTS = 50  # the summary lists at most this many distinct hosts; the rest go to "(other)"

LIMIT_PHRASES = ("rate limit", "daily limit", "daily cap", "token cap")


def _records(path: Path) -> Iterator[dict[str, Any]]:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue  # a damaged line is skipped here; the journal chain check reports it
        if isinstance(rec, dict):
            yield rec


def _limit_kind(decision: str) -> str | None:
    lower = decision.lower()
    return next((p for p in LIMIT_PHRASES if p in lower), None)


def summarize(folder: str | Path, background_events: dict[str, int] | None = None,
              journal_key: bytes | None = None) -> dict[str, Any]:
    folder = Path(folder)
    journal_path = folder / "journal.jsonl"
    intact, count = verify(journal_path, journal_key)
    audit_intact, _ = verify_audit_chain(folder / "audit.jsonl")
    intact = intact and audit_intact
    journal = list(_records(journal_path))
    events = Counter(str(r.get("event", "")) for r in journal)
    decided = Counter(str(r.get("decision", "")) for r in journal if r.get("event") == "approval_decided")
    bg = Counter(background_events or {})

    asked = events["approval_requested"] + bg["approval_requested"]
    approved = decided["approve"] + bg["approval_granted"]
    denied = decided["deny"] + bg["approval_denied"] + events["approval_expired"]  # no answer counts as a denial

    tools: Counter = Counter()
    refused: Counter = Counter()
    limits: Counter = Counter()
    hosts: dict[str, Counter] = {}
    cloud: Counter = Counter()
    from .egress import load_hosts  # the owner's current list: only names on it are shown as names
    listed = load_hosts(folder)
    for rec in _records(folder / "audit.jsonl"):
        decision = str(rec.get("decision", ""))
        tool = str(rec.get("tool", ""))
        if decision == "attempt":
            continue  # written before the action; the line after it says how it went
        if "host" in rec:  # an egress or cloud record: one per remote call
            bucket = "allowed" if decision == "allow" else "refused"
            label = _host_label(rec.get("host"))
            if label not in listed and not label.startswith("(") and tool != "web.browse":
                label = "(unlisted host)"  # a name the model or a page chose: never shown as text
            # web.browse hosts are validated names (normalize_host), so they are shown as names
            if label not in hosts and len(hosts) >= MAX_HOSTS:
                label = "(other)"
            hosts.setdefault(label, Counter())[bucket] += 1
            if tool == "model.cloud":
                cloud[bucket] += 1
            if bucket == "refused" and (kind := _limit_kind(decision)):
                limits[kind] += 1
            elif bucket == "refused":
                refused[f"remote host refused: {decision[len('deny: '):][:60] or 'refused'}"] += 1  # counts as a denial
            continue
        if decision == "allow":
            tools[tool] += 1
        elif decision.startswith("deny: egress:"):
            continue  # the egress record for this call is already counted above
        elif kind := _limit_kind(decision):
            limits[kind] += 1
        elif decision.startswith("deny"):
            refused[decision[len("deny: "):][:60] or "refused"] += 1

    return {
        "chain": {"intact": intact, "records": count if intact else None, "last_good_record": count},
        "chat_turns": events["chat"],
        "tools": dict(tools.most_common()),
        "approvals": {"asked": asked, "approved": approved, "denied": denied,
                      "used": events["approval_used"] + bg["approval_used"],
                      "unanswered": max(0, asked - approved - denied)},
        "refused_calls": dict(refused.most_common()),
        "limit_refusals": dict(limits.most_common()),
        "egress": {"hosts": {h: dict(c) for h, c in sorted(hosts.items())}},
        "cloud_calls": {"allowed": cloud["allowed"], "refused": cloud["refused"]},
    }


def _host_label(raw: object) -> str:
    """A host name from the log, or a fixed placeholder. Text from a refused URL is never shown as a host."""
    from .egress import normalize_host
    if not raw:
        return "(unknown)"
    try:
        return normalize_host(str(raw))
    except ValueError:
        return "(not a plain host name)"


def route_contract(summary: dict[str, Any]) -> dict[str, Any]:
    """The fixed JSON the desktop app reads from GET /api/v1/audit/summary. Field names are a contract."""
    return {
        "tools": [{"name": name, "count": count} for name, count in summary["tools"].items()],
        "approvals": {k: summary["approvals"][k] for k in ("asked", "approved", "denied")},
        "denials": sum(summary["refused_calls"].values()),
        "egress_hosts": list(summary["egress"]["hosts"].keys()),
        "limit_refusals": sum(summary["limit_refusals"].values()),
        "chain_ok": bool(summary["chain"]["intact"]),  # journal and audit file together
        "safe_mode": bool(summary.get("safe_mode", False)),
    }


def render(summary: dict[str, Any]) -> list[str]:
    """Plain sentences for a person to read."""
    chain = summary["chain"]
    lines = []
    if chain["intact"]:
        lines.append(f"Journal: intact, {chain['records']} records checked.")
    else:
        lines.append(f"Journal: BROKEN after record {chain['last_good_record']}. "
                     "Some records were edited, removed or reordered after that point.")
    lines.append(f"Chat turns: {summary['chat_turns']}.")
    tools = summary["tools"]
    lines.append(("Tools used: " + ", ".join(f"{t} {n}" for t, n in tools.items()) + ".") if tools else "No tools used.")
    a = summary["approvals"]
    lines.append(f"Approvals: asked {a['asked']}, approved {a['approved']}, denied {a['denied']}, "
                 f"used {a['used']}, unanswered {a['unanswered']}.")
    refused = summary["refused_calls"]
    total = sum(refused.values())
    lines.append(f"Refused calls: {total}." + (" " + "; ".join(f"{r} ({n})" for r, n in refused.items()) + "." if refused else ""))
    limits = summary["limit_refusals"]
    lines.append(f"Limit refusals: {sum(limits.values())}."
                 + (" " + ", ".join(f"{k} {n}" for k, n in limits.items()) + "." if limits else ""))
    hosts = summary["egress"]["hosts"]
    if hosts:
        parts = [f"{h} ({c.get('allowed', 0)} allowed, {c.get('refused', 0)} refused)" for h, c in hosts.items()]
        lines.append("Remote hosts touched: " + "; ".join(parts) + ".")
    else:
        lines.append("No remote hosts touched.")
    c = summary["cloud_calls"]
    lines.append(f"Cloud model calls: {c['allowed']} allowed, {c['refused']} refused.")
    if "credit" in summary:
        from .credit import rupees
        c = summary["credit"]
        lines.append(f"Credit balance: {rupees(c['balance_paise'])}" +
                     ("" if c["chain_ok"] else " (ledger FAILED its check)") + ".")
    lines.append("Safe mode is ON: only reads run, background tasks are paused." if summary.get("safe_mode")
                 else "Safe mode is off.")
    return lines
