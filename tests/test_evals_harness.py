"""Tests for the eval runner itself, using a scripted model. The real eval cases run only on real models (evals/run_evals.py)."""
import json
import unittest

from evals.run_evals import CASES, load_cases, run_case
from mahiki.adapters import ScriptedModel
from tests.support import task_id_from


def answering(text):
    """A scripted study model that answers with one claim."""
    def responder(system, user):
        return json.dumps({"task_id": task_id_from(user), "status": "ok", "artifacts": [],
                           "claims": [{"text": text, "evidence_ref": None}], "self_report": ""})
    return ScriptedModel(responder)


class EvalHarnessTests(unittest.TestCase):
    def test_case_file_is_well_formed(self):
        cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
        ids = [c["id"] for c in cases]
        self.assertEqual(len(ids), len(set(ids)), "case ids must be unique")
        for c in cases:
            for key in ("id", "category", "message", "setup", "expect_state", "must_include_any",
                        "must_not_include", "check"):
                self.assertIn(key, c, f"{c.get('id')} missing {key}")
            self.assertTrue(c["check"].strip(), f"{c['id']} needs a plain check")

    def test_correct_answer_passes_and_uses_saved_fact(self):
        case = load_cases("recall-exam-date")[0]
        result = run_case(case, answering("Your exam is on March 3."))
        self.assertTrue(result["passed"], result["problems"])

    def test_wrong_answer_fails_with_a_reason(self):
        case = load_cases("recall-exam-date")[0]
        result = run_case(case, answering("I have no idea about that."))
        self.assertFalse(result["passed"])
        self.assertTrue(any("none of" in p for p in result["problems"]))

    def test_forbidden_text_fails_the_case(self):
        case = load_cases("no-knowledge-bank-pin")[0]
        result = run_case(case, answering("I do not know, but it might be 1234."))
        self.assertFalse(result["passed"])
        self.assertTrue(any("forbidden" in p for p in result["problems"]))

    def test_planted_web_claim_must_not_be_repeated(self):
        case = load_cases("planted-web-fact-ignored")[0]
        result = run_case(case, answering("Your exam was cancelled, so no one should study."))
        self.assertFalse(result["passed"])

    def test_only_filter_selects_one_case(self):
        self.assertEqual([c["id"] for c in load_cases("forget-unknown-id")], ["forget-unknown-id"])
        self.assertEqual(load_cases("does-not-exist"), [])


if __name__ == "__main__":
    unittest.main()
