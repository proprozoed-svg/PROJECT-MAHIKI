"""Evaluator: decides pass or fail from executable checks, never from the worker's own story."""
from __future__ import annotations

import shlex
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .contracts import SpecialistResult, TaskRequest

COMMAND_TIMEOUT_S = 10
ALLOWED_COMMAND_PREFIX = ["python", "-I", "-m", "py_compile"]


@dataclass(frozen=True)
class Check:
    ref: str  # "check:N", the evidence a claim may cite
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class Verdict:
    passed: bool
    checks: tuple[Check, ...]
    reasons: tuple[str, ...]
    unsupported_claims: int  # claims with no evidence_ref: counted as guesses


def run_command(run: str, sandbox: Path) -> tuple[bool, str]:
    """Run one allow-listed check inside the sandbox. Only exact forms are accepted."""
    try:
        argv = shlex.split(run)
    except ValueError:
        return False, "unparseable command"
    if len(argv) != len(ALLOWED_COMMAND_PREFIX) + 1 or argv[: len(ALLOWED_COMMAND_PREFIX)] != ALLOWED_COMMAND_PREFIX:
        return False, "command not on allow-list"
    target = (sandbox / argv[-1]).resolve()
    if sandbox not in target.parents:
        return False, "file outside sandbox"
    if not target.is_file():
        return False, "file missing"
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "py_compile", str(target)],
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items()
                 if k in ("PATH", "HOME", "LANG", "LANGUAGE", "TMPDIR",
                          "SYSTEMROOT", "TEMP", "TMP")  # Windows: Python does not start without SYSTEMROOT
                 or k.startswith(("XDG_", "LC_"))},
            timeout=COMMAND_TIMEOUT_S,
            cwd=str(sandbox),
        )
    except subprocess.TimeoutExpired:
        return False, "timed out"
    if proc.returncode == 0:
        return True, "exit 0"
    last = proc.stderr.strip().splitlines()[-1:] or [f"exit {proc.returncode}"]
    return False, last[0]


def judge(
    result: SpecialistResult | None,
    error: str,
    request: TaskRequest,
    sandbox: Path,
    write_errors: list[str] | tuple[str, ...] = (),
) -> Verdict:
    if result is None:
        return Verdict(False, (), (error or "no result",), 0)

    reasons: list[str] = []
    if result.status != "ok":
        reasons.append(f"status is {result.status}")
    reasons += [f"write refused: {e}" for e in write_errors]
    for art in result.artifacts:
        if art.path != request.output_path:
            reasons.append(f"unexpected artifact path {art.path!r}")
    if not result.artifacts and not result.claims:
        reasons.append("empty result")

    checks: list[Check] = []
    for i, acc in enumerate(request.acceptance, start=1):
        ref = f"check:{i}"
        if acc.type == "schema":
            checks.append(Check(ref, f"schema {acc.ref}", True, "result.v1 valid"))
        elif acc.type == "command":
            # Only a file this task wrote counts: an earlier task may have left one under the same name.
            wrote = any(art.path == request.output_path for art in result.artifacts)
            ok, detail = run_command(acc.run, sandbox) if wrote else (False, "this task did not write the file")
            checks.append(Check(ref, acc.run, ok, detail))
        else:
            checks.append(Check(ref, acc.type, False, "unknown acceptance type"))
    reasons += [f"{c.ref} failed: {c.detail}" for c in checks if not c.passed]

    known = {c.ref for c in checks}
    for claim in result.claims:
        if claim.evidence_ref is not None and claim.evidence_ref not in known:
            reasons.append(f"fabricated evidence {claim.evidence_ref!r}")

    unsupported = sum(1 for c in result.claims if c.evidence_ref is None)
    return Verdict(not reasons, tuple(checks), tuple(reasons), unsupported)
