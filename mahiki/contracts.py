"""Message contracts: what Core sends to a specialist, and what comes back (result.v1)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STATUSES = ("ok", "failed", "needs_input")
# A specialist returns a summary, not its working. These caps keep it that way.
MAX_CLAIMS = 20
MAX_CLAIM_CHARS = 400
MAX_SELF_REPORT_CHARS = 280
MAX_OUTPUT_CHARS = 16_000  # a whole specialist reply; bigger is rejected before parsing
MAX_PATH_CHARS = 260
MAX_REASON_CHARS = 200
# Tools a specialist may ASK for. Asking is not allowing: Core and the gateway decide.
# tool name -> exact argument keys it must carry.
REQUESTABLE_TOOLS: dict[str, tuple[str, ...]] = {"fs.delete": ("path",)}


class ContractError(ValueError):
    """A specialist output does not match result.v1."""


@dataclass(frozen=True)
class Acceptance:
    """A check written by Core before the work starts. Workers never write these."""

    type: str  # "schema" or "command"
    run: str = ""  # command: argv string, e.g. "python -I -m py_compile solution.py"
    ref: str = ""  # schema: contract name


@dataclass(frozen=True)
class TaskRequest:
    task_id: str
    trace_id: str
    to: str
    goal: str  # user text: treated as data
    output_path: str  # the only file the specialist may produce ("" = none)
    acceptance: tuple[Acceptance, ...]
    tools_allowed: frozenset[str] = frozenset()
    max_tokens: int = 2000
    data_trust: str = "untrusted"
    tools_requestable: frozenset[str] = frozenset()  # what this task may ask the gateway for


@dataclass(frozen=True)
class Artifact:
    path: str
    content: str


@dataclass(frozen=True)
class Claim:
    text: str
    evidence_ref: str | None  # e.g. "check:2". None means the claim is a guess.


@dataclass(frozen=True)
class ToolRequest:
    """A specialist's ask for one tool call. Core passes it to the gateway; it never runs on its own."""

    tool: str
    args: dict
    reason: str


@dataclass(frozen=True)
class SpecialistResult:
    task_id: str
    status: str
    artifacts: tuple[Artifact, ...]
    claims: tuple[Claim, ...]
    self_report: str = ""  # free text, never counted as proof
    tool_request: ToolRequest | None = None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _parse_tool_request(raw: Any, status: str) -> ToolRequest | None:
    """None or a strictly checked request. Anything else raises ContractError."""
    if raw is None:
        return None
    _require(isinstance(raw, dict), "tool_request must be an object or null")
    _require(set(raw) <= {"tool", "args", "reason"}, "tool_request has unknown keys")
    _require(status == "ok", "tool_request is only allowed with status ok")
    tool = raw.get("tool")
    _require(isinstance(tool, str) and tool in REQUESTABLE_TOOLS, f"tool not requestable: {tool!r}")
    args = raw.get("args")
    _require(isinstance(args, dict), "tool_request args must be an object")
    _require(set(args) == set(REQUESTABLE_TOOLS[tool]), f"args for {tool} must be exactly {REQUESTABLE_TOOLS[tool]}")
    path = args["path"]
    _require(isinstance(path, str) and 0 < len(path) <= MAX_PATH_CHARS, f"path must be 1 to {MAX_PATH_CHARS} chars")
    _require(all(ord(ch) >= 32 for ch in path), "path has control characters")
    reason = raw.get("reason", "")
    _require(isinstance(reason, str) and len(reason) <= MAX_REASON_CHARS, f"reason must be text up to {MAX_REASON_CHARS} chars")
    return ToolRequest(tool, {"path": path}, reason)


def parse_result(raw: Any, expected_task_id: str) -> SpecialistResult:
    """Validate a decoded JSON object against result.v1. Raises ContractError."""
    _require(isinstance(raw, dict), "result must be a JSON object")
    _require(raw.get("task_id") == expected_task_id, "task_id does not match the request")
    status = raw.get("status")
    _require(status in STATUSES, f"bad status: {status!r}")

    arts = raw.get("artifacts")
    _require(isinstance(arts, list), "artifacts must be a list")
    artifacts = []
    for a in arts:
        _require(
            isinstance(a, dict) and isinstance(a.get("path"), str) and isinstance(a.get("content"), str),
            "each artifact needs string path and content",
        )
        artifacts.append(Artifact(a["path"], a["content"]))

    raw_claims = raw.get("claims")
    _require(isinstance(raw_claims, list), "claims must be a list")
    _require(len(raw_claims) <= MAX_CLAIMS, f"too many claims (max {MAX_CLAIMS})")
    claims = []
    for c in raw_claims:
        _require(isinstance(c, dict) and isinstance(c.get("text"), str), "each claim needs string text")
        _require(len(c["text"]) <= MAX_CLAIM_CHARS, f"claim too long (max {MAX_CLAIM_CHARS} chars)")
        ev = c.get("evidence_ref")
        _require(ev is None or isinstance(ev, str), "evidence_ref must be a string or null")
        claims.append(Claim(c["text"], ev))

    self_report = raw.get("self_report", "")
    _require(isinstance(self_report, str), "self_report must be a string")
    _require(len(self_report) <= MAX_SELF_REPORT_CHARS, f"self_report too long (max {MAX_SELF_REPORT_CHARS})")
    tool_request = _parse_tool_request(raw.get("tool_request"), status)
    return SpecialistResult(expected_task_id, status, tuple(artifacts), tuple(claims), self_report, tool_request)
