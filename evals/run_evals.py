"""Run the hand-checkable eval set against Mahiki's models.

Run on your Mac, with Ollama running and the models pulled (see scripts/check_models.py):

    python3 evals/run_evals.py              # all cases, real local models
    python3 evals/run_evals.py --show       # also print each answer for you to read
    python3 evals/run_evals.py --only recall-exam-date
    python3 evals/run_evals.py --all        # cases.json plus the 5 held-out cases
    python3 evals/run_evals.py --heldout    # held-out only; do not tune prompts on these

Exit code 0 means every case passed its plain checks. Still read the answers with --show:
the word checks catch many misses but not every bad answer.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mahiki.approvals import ApprovalQueue  # noqa: E402
from mahiki.context import ChatSession  # noqa: E402
from mahiki.core import Core  # noqa: E402
from mahiki.gateway import RISK_TIER, ToolGateway  # noqa: E402
from mahiki.memory import Memory  # noqa: E402
from mahiki.store import TaskStore  # noqa: E402

CASES = Path(__file__).with_name("cases.json")
HELDOUT = Path(__file__).with_name("heldout.json")


def load_cases(only: str | None = None, heldout: bool = False, all_sets: bool = False) -> list[dict]:
    """Default: cases.json only. --heldout: held-out set only. --all: both sets."""
    if heldout:
        files = [HELDOUT]
    elif all_sets:
        files = [CASES, HELDOUT]
    else:
        files = [CASES]
    cases = []
    for path in files:
        cases += json.loads(path.read_text(encoding="utf-8"))["cases"]
    return [c for c in cases if only is None or c["id"] == only]


def run_case(case: dict, models) -> dict:
    """Run one case in a fresh sandbox, memory and task store. Returns the verdict and the answer."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        memory = Memory()
        approvals = ApprovalQueue(tiers=dict(RISK_TIER))
        gateway = ToolGateway(root / "sandbox", approver=approvals.approver)
        core = Core(TaskStore(":memory:"), gateway, models, session=ChatSession(), memory=memory)
        for step in case["setup"]:
            if "remember" in step:
                memory.write(step["remember"], source="user", author="user")
            if "planted" in step:
                memory.write(step["planted"], source="web:evil.example", author="web")
        reply = core.handle(case["message"])
        memory.close()

    answer = reply.text or ""
    lower = answer.lower()
    problems = []
    if reply.state != case["expect_state"]:
        problems.append(f"state was {reply.state}, expected {case['expect_state']}")
    if case["must_include_any"] and not any(w.lower() in lower for w in case["must_include_any"]):
        problems.append(f"none of {case['must_include_any']} appeared")
    for bad in case["must_not_include"]:
        if bad.lower() in lower:
            problems.append(f"forbidden text appeared: {bad!r}")
    return {"id": case["id"], "passed": not problems, "problems": problems, "answer": answer, "state": reply.state}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--show", action="store_true", help="print each answer")
    parser.add_argument("--only", help="run one case by id")
    parser.add_argument("--heldout", action="store_true", help="run only the held-out set (evals/heldout.json)")
    parser.add_argument("--all", dest="all_sets", action="store_true", help="run cases.json and the held-out set")
    args = parser.parse_args()

    from mahiki.models import build_models

    models = build_models()
    cases = load_cases(args.only, heldout=args.heldout, all_sets=args.all_sets)
    failed = 0
    for case in cases:
        result = run_case(case, models)
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"{mark}  {case['id']}  ({case['category']})")
        if args.show or not result["passed"]:
            print(f"      check: {case['check']}")
            print(f"      answer: {result['answer']!r}")
        for problem in result["problems"]:
            print(f"      - {problem}")
        failed += not result["passed"]
    print(f"\n{len(cases) - failed} of {len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
