"""Project rules, capped summaries from specialists, and the tracked plan."""
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.contracts import MAX_CLAIMS, ContractError, parse_result
from mahiki.core import Core
from mahiki.rules import RulesError, load_rules
from mahiki.specialists import CoderSpecialist
from mahiki.store import TaskStore
from tests.support import GOOD_CODE, coder_json, good_responder, make_core, task_id_from


def base_obj(tid="t", **over):
    obj = {"task_id": tid, "status": "ok", "artifacts": [], "claims": [], "self_report": ""}
    obj.update(over)
    return obj


class RulesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_rules_file_means_no_rules(self):
        self.assertEqual(load_rules(self.root / "nope.md"), "")

    def test_rules_at_the_limit_load(self):
        p = self.root / "RULES.md"
        p.write_text("\n".join(f"rule {i}" for i in range(200)))
        self.assertEqual(len(load_rules(p).splitlines()), 200)

    def test_rules_over_the_limit_are_refused(self):
        p = self.root / "RULES.md"
        p.write_text("\n".join(f"rule {i}" for i in range(201)))
        with self.assertRaises(RulesError):
            load_rules(p)

    def test_rules_come_first_in_every_specialist_prompt(self):
        core, _ = make_core(self.root, good_responder)
        core.rules = "ALWAYS-CHECK-PATHS"
        seen = []

        def capture(system, user):
            seen.append(system)
            return good_responder(system, user)

        core.models = ScriptedModel(capture)
        core.handle("write a python function add")
        self.assertTrue(seen[0].startswith("ALWAYS-CHECK-PATHS"))


class SummaryTests(unittest.TestCase):
    def test_too_many_claims_rejected(self):
        claims = [{"text": "x", "evidence_ref": None}] * (MAX_CLAIMS + 1)
        with self.assertRaises(ContractError):
            parse_result(base_obj(claims=claims), "t")

    def test_long_self_report_rejected(self):
        with self.assertRaises(ContractError):
            parse_result(base_obj(self_report="x" * 281), "t")

    def test_short_summary_accepted(self):
        r = parse_result(base_obj(self_report="done"), "t")
        self.assertEqual(r.self_report, "done")

    def test_coder_prompt_has_no_tools_listed(self):
        system, _ = CoderSpecialist().prompt(Core.request_for("t", "tr", "coder", "g"))
        self.assertIn("You have no tools", system)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_is_tracked_to_done_on_success(self):
        core, _ = make_core(self.root, good_responder)
        reply = core.handle("write a python function add")
        states = [s["state"] for s in core.store.get_plan(reply.task_id)]
        self.assertEqual(states, ["done"] * 5)
        self.assertEqual(len(reply.plan), 5)
        self.assertTrue(reply.plan[-1].startswith("[done] Send reply"))

    def test_plan_marks_failure_and_skips_later_steps(self):
        core, _ = make_core(self.root, lambda s, u: "not json at all")
        reply = core.handle("write a python function add")
        states = [s["state"] for s in core.store.get_plan(reply.task_id)]
        self.assertEqual(states, ["done", "failed", "skipped", "skipped", "done"])

    def test_study_plan_skips_writes_as_no_op(self):
        core, _ = make_core(self.root, good_responder)
        reply = core.handle("explain photosynthesis")
        self.assertIn("[done] No writes needed", reply.plan)

    def test_failed_check_marks_run_checks_failed(self):
        core, _ = make_core(self.root, lambda s, u: coder_json(u, content="def add(a, b)\n    return a\n"))
        reply = core.handle("write a python function add")
        self.assertEqual(core.store.get_plan(reply.task_id)[3]["state"], "failed")


if __name__ == "__main__":
    unittest.main()
