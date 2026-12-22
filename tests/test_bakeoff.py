"""Bake-off harness: gate maths, failure reasons, report files. Uses stub models only, so it proves plumbing, not model quality."""
import json
import tempfile
import unittest
from pathlib import Path

from evals import bakeoff
from evals.bakeoff import ModelReport, CaseResult, pick_winner, run_model, stub_models, to_json
from mahiki.adapters import LocalOpenAIAdapter


def report(name, valid, total=25, latency=0.1):
    r = ModelReport(name)
    for i in range(total):
        ok = i < valid
        r.results.append(CaseResult(f"c{i}", ok, "ok" if ok else "invalid: x", latency))
    return r


class GateTests(unittest.TestCase):
    def test_all_cases_are_counted(self):
        self.assertEqual(len(bakeoff.load_cases()), 25)

    def test_exactly_ninety_percent_passes_the_gate(self):
        winner = pick_winner([report("edge", 9, total=10)], 0.90)
        self.assertIsNotNone(winner)
        self.assertEqual(winner.model, "edge")

    def test_just_under_ninety_percent_fails(self):
        self.assertIsNone(pick_winner([report("under", 22, total=25)], 0.90))  # 88%

    def test_highest_rate_wins_then_faster_median(self):
        a = report("a", 24, latency=0.5)
        b = report("b", 24, latency=0.2)
        c = report("c", 23, latency=0.01)
        self.assertEqual(pick_winner([a, b, c], 0.90).model, "b")

    def test_stub_run_passes_one_model_and_fails_the_other(self):
        reports = [run_model(n, m, bakeoff.load_cases()) for n, m in stub_models().items()]
        self.assertEqual((reports[0].valid, reports[0].total), (23, 25))
        self.assertEqual((reports[1].valid, reports[1].total), (19, 25))
        data = to_json(reports, 0.90, stub=True)
        self.assertEqual(data["winner"], "stub-passes-gate")
        self.assertTrue(data["stub"])


class FailureReasonTests(unittest.TestCase):
    def test_prose_is_counted_as_invalid_json(self):
        model = stub_models()["stub-fails-gate"]
        r = run_model("m", model, bakeoff.load_cases(limit=3))
        self.assertEqual(r.failure_counts().get("invalid: no JSON object in output"), 3)

    def test_unreachable_server_is_a_call_failure_not_a_crash(self):
        adapter = LocalOpenAIAdapter(base_url="http://127.0.0.1:1", model="none", timeout=1)
        r = run_model("dead", adapter, bakeoff.load_cases(limit=2))
        self.assertEqual(r.valid, 0)
        self.assertTrue(all(res.reason.startswith("call failed") for res in r.results))

    def test_wrong_task_id_is_invalid(self):
        from mahiki.adapters import ScriptedModel
        wrong = ScriptedModel(lambda s, u: json.dumps({"task_id": "other", "status": "ok", "artifacts": [],
                                                      "claims": [], "self_report": ""}))
        r = run_model("wrong", wrong, bakeoff.load_cases(limit=1))
        self.assertFalse(r.results[0].valid)
        self.assertIn("task_id", r.results[0].reason)


class ReportTests(unittest.TestCase):
    def test_report_files_are_written_and_marked_as_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "bakeoff")
            code = bakeoff.main(["--stub", "--out", out])
            self.assertEqual(code, 0)
            md = Path(out + ".md").read_text(encoding="utf-8")
            self.assertIn("STUB RUN", md)
            self.assertIn("Winner: **stub-passes-gate**", md)
            data = json.loads(Path(out + ".json").read_text(encoding="utf-8"))
            self.assertEqual(data["winner"], "stub-passes-gate")

    def test_exit_code_is_one_when_no_model_passes(self):
        self.assertEqual(bakeoff.main(["--stub", "--url", "http://127.0.0.1:1", "--models", "x", "--limit", "2"]), 1)


if __name__ == "__main__":
    unittest.main()


class HostileInputTests(unittest.TestCase):
    """Security findings on PR #42: hostile replies, cloud tags, remote addresses, long text."""

    HOSTILE = {
        "deep nesting": "{" + '"a":' + "[" * 200000 + "}",
        "deep objects": '{"a":' * 100000 + "}",
        "huge number": '{"task_id": ' + "9" * 10000 + "}",
    }

    def test_hostile_replies_are_misses_not_crashes(self):
        from mahiki.adapters import ScriptedModel
        for name, text in self.HOSTILE.items():
            r = run_model(name, ScriptedModel(lambda s, u, t=text: t), bakeoff.load_cases(limit=2))
            self.assertEqual(r.valid, 0, name)

    def test_long_status_is_truncated_in_the_report(self):
        from mahiki.adapters import ScriptedModel
        text = json.dumps({"task_id": "bake-x", "status": "A" * 100_000})
        r = run_model("m", ScriptedModel(lambda s, u: text), [{"id": "x", "message": "hi"}])
        self.assertLess(len(r.results[0].reason), 200)
        self.assertLess(len(bakeoff.render_markdown([r], 0.9, False)), 5_000)

    def test_cloud_tag_and_public_url_are_refused_by_the_cli(self):
        with self.assertRaises(SystemExit):
            bakeoff.main(["--models", "gpt-oss:120b-cloud", "--limit", "1"])
        with self.assertRaises(SystemExit):
            bakeoff.main(["--models", "x", "--url", "https://models.example.com", "--limit", "1"])
