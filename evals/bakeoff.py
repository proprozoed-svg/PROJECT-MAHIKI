"""Main-model bake-off: which local model gives valid result.v1 JSON often enough for the schema gate.

The gate is 90% valid JSON across the cases in evals/cases.json. Each case is sent through the same
specialist prompt Mahiki uses at runtime, and the output must parse as result.v1 with the right task_id.

Run on your Mac, with Ollama running and both models pulled:

    ollama pull gemma4:12b
    ollama pull qwen3.5:9b
    python3 evals/bakeoff.py --models gemma4:12b,qwen3.5:9b --out evals/reports/bakeoff

That writes evals/reports/bakeoff.md (for reading) and evals/reports/bakeoff.json (raw numbers).

Check the plumbing without a model, using two deterministic fake models:

    python3 evals/bakeoff.py --stub

A stub run proves the harness works. It says nothing about any real model.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mahiki.adapters import LocalOpenAIAdapter, ModelAdapter, ModelError, ScriptedModel  # noqa: E402
from mahiki.contracts import ContractError, TaskRequest  # noqa: E402
from mahiki.models import check_local_model, check_local_url  # noqa: E402
from mahiki.specialists import StudySpecialist, parse_model_text  # noqa: E402

CASES = Path(__file__).with_name("cases.json")
DEFAULT_GATE = 0.90
DEFAULT_MODELS = ("gemma4:12b", "qwen3.5:9b")
STUB_RUN_WARNING = "STUB RUN: deterministic fake models. This proves the harness only, not any real model."


@dataclass
class CaseResult:
    case_id: str
    valid: bool
    reason: str  # "ok", "call failed: ...", or "invalid: ..."
    latency_s: float


@dataclass
class ModelReport:
    model: str
    results: list[CaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def valid(self) -> int:
        return sum(r.valid for r in self.results)

    @property
    def rate(self) -> float:
        return self.valid / self.total if self.total else 0.0

    @property
    def median_latency(self) -> float:
        times = [r.latency_s for r in self.results]
        return statistics.median(times) if times else 0.0

    def failure_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self.results:
            if not r.valid:
                counts[r.reason] = counts.get(r.reason, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def load_cases(limit: int | None = None) -> list[dict]:
    """All cases in cases.json. Every case is one prompt, so the gate counts the whole set."""
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    return cases[:limit] if limit else cases


def request_for(case: dict) -> TaskRequest:
    return TaskRequest(
        task_id=f"bake-{case['id']}",
        trace_id=f"bake-{case['id']}",
        to="study",
        goal=case["message"],
        output_path="",
        acceptance=(),
    )


REASON_CHARS = 160  # a hostile reply must not put long text into the report


def run_one(model: ModelAdapter, case: dict) -> CaseResult:
    """One case through the runtime prompt. Valid only if the reply parses as result.v1.

    Any failure is recorded as a miss. Nothing from one case can end the whole bake-off.
    """
    req = request_for(case)
    spec = StudySpecialist()
    system, user = spec.prompt(req)
    start = time.perf_counter()
    try:
        text = model.complete(system, user, req.max_tokens)
    except Exception as exc:  # noqa: BLE001 - one bad case must not end the run
        reason = str(exc) if isinstance(exc, ModelError) else type(exc).__name__
        return CaseResult(case["id"], False, f"call failed: {reason}"[:REASON_CHARS], time.perf_counter() - start)
    latency = time.perf_counter() - start
    try:
        parse_model_text(text, req.task_id)
    except ContractError as exc:
        return CaseResult(case["id"], False, f"invalid: {exc}"[:REASON_CHARS], latency)
    except Exception as exc:  # noqa: BLE001
        return CaseResult(case["id"], False, f"invalid: {type(exc).__name__}", latency)
    return CaseResult(case["id"], True, "ok", latency)


def run_model(name: str, model: ModelAdapter, cases: list[dict]) -> ModelReport:
    report = ModelReport(name)
    for case in cases:
        report.results.append(run_one(model, case))
    return report


def pick_winner(reports: list[ModelReport], gate: float) -> ModelReport | None:
    """Highest valid rate among models that pass the gate. Ties go to the faster median latency."""
    passing = [r for r in reports if r.rate >= gate]
    if not passing:
        return None
    return max(passing, key=lambda r: (r.rate, -r.median_latency))


def render_markdown(reports: list[ModelReport], gate: float, stub: bool) -> str:
    lines = ["# Main-model bake-off: schema gate", ""]
    if stub:
        lines += [f"> {STUB_RUN_WARNING}", ""]
    lines += [
        f"Gate: at least {gate:.0%} valid result.v1 JSON on the cases in cases.json ({reports[0].total if reports else 0} cases).",
        "",
        "| Model | Valid | Rate | Gate | Median latency (s) |",
        "|---|---|---|---|---|",
    ]
    for r in reports:
        verdict = "PASS" if r.rate >= gate else "FAIL"
        lines.append(f"| {r.model} | {r.valid}/{r.total} | {r.rate:.0%} | {verdict} | {r.median_latency:.2f} |")
    winner = pick_winner(reports, gate)
    lines += [""]
    lines.append(f"Winner: **{winner.model}**." if winner else "Winner: none. No model passed the gate.")
    lines += ["", "## Failures by reason", ""]
    for r in reports:
        lines.append(f"### {r.model}")
        counts = r.failure_counts()
        if not counts:
            lines.append("No failures.")
        for reason, n in counts.items():
            lines.append(f"- {n} x {reason}")
        lines.append("")
    lines += ["## Per case", "", "| Case | " + " | ".join(r.model for r in reports) + " |", "|---|" + "---|" * len(reports)]
    case_ids = [res.case_id for res in reports[0].results] if reports else []
    for i, cid in enumerate(case_ids):
        cells = ["ok" if r.results[i].valid else "miss" for r in reports]
        lines.append(f"| {cid} | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def to_json(reports: list[ModelReport], gate: float, stub: bool) -> dict:
    winner = pick_winner(reports, gate)
    return {
        "stub": stub,
        "gate": gate,
        "winner": winner.model if winner else None,
        "models": [
            {
                "model": r.model,
                "valid": r.valid,
                "total": r.total,
                "rate": round(r.rate, 4),
                "passed_gate": r.rate >= gate,
                "median_latency_s": round(r.median_latency, 4),
                "failures": r.failure_counts(),
            }
            for r in reports
        ],
    }


def stub_model(invalid_first: int, fail_call_on: int | None = None) -> ScriptedModel:
    """Deterministic fake. The first `invalid_first` cases get prose with no JSON; one case can fail the call."""
    seen = {"n": 0}

    def responder(system: str, user: str) -> str:
        n = seen["n"]
        seen["n"] += 1
        if fail_call_on is not None and n == fail_call_on:
            raise ModelError("stub connection refused")
        task_id = user.split("\n", 1)[0].removeprefix("task_id: ").strip()
        if n < invalid_first:
            return "Sure! Here is my answer in plain words, with no JSON at all."
        return json.dumps(
            {"task_id": task_id, "status": "ok", "artifacts": [],
             "claims": [{"text": "stub answer", "evidence_ref": None}], "self_report": ""}
        )

    return ScriptedModel(responder)


def stub_models() -> dict[str, ModelAdapter]:
    # 23 of 25 valid is 92%: passes the 90% gate. 20 of 25 is 80%: fails.
    return {
        "stub-passes-gate": stub_model(invalid_first=2),
        "stub-fails-gate": stub_model(invalid_first=5, fail_call_on=7),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS), help="comma-separated Ollama model ids")
    parser.add_argument("--url", default="http://localhost:11434", help="local OpenAI-style server")
    parser.add_argument("--gate", type=float, default=DEFAULT_GATE, help="minimum valid rate, 0 to 1")
    parser.add_argument("--limit", type=int, help="only the first N cases")
    parser.add_argument("--stub", action="store_true", help="use two deterministic fake models")
    parser.add_argument("--out", help="write <out>.md and <out>.json")
    args = parser.parse_args(argv)

    cases = load_cases(args.limit)
    if args.stub:
        adapters = stub_models()
    else:
        try:
            base_url = check_local_url(args.url, allow_remote=os.environ.get("MAHIKI_ALLOW_REMOTE_LOCAL") == "1")
            names = [check_local_model(m.strip()) for m in args.models.split(",") if m.strip()]
        except ValueError as exc:
            parser.error(str(exc))
        adapters = {n: LocalOpenAIAdapter(base_url=base_url, model=n) for n in names}
    reports = [run_model(name, adapter, cases) for name, adapter in adapters.items()]

    markdown = render_markdown(reports, args.gate, args.stub)
    print(markdown)
    if args.out:
        md_path, json_path = Path(args.out + ".md"), Path(args.out + ".json")
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(markdown, encoding="utf-8")
        json_path.write_text(json.dumps(to_json(reports, args.gate, args.stub), indent=2), encoding="utf-8")
        print(f"wrote {md_path} and {json_path}")
    return 0 if pick_winner(reports, args.gate) else 1


if __name__ == "__main__":
    sys.exit(main())
