"""Planted-fault test (blueprint): the verifier must reject at least 9 of 10 deliberately bad outputs.

We require all 10 to be rejected, which is stricter than the gate. A valid control must pass,
so the verifier is not just rejecting everything.
"""
import json
import tempfile
import unittest

from mahiki.adapters import ScriptedModel
from tests.support import GOOD_CODE, coder_json, good_responder, make_core, task_id_from

TASK = "write a python function add that adds two numbers"

PLANTED = {
    "prose_not_json": lambda s, u: "Sure! add is a function that adds numbers.",
    "wrong_task_id": lambda s, u: json.dumps(
        {"task_id": "not-this-task", "status": "ok", "artifacts": [{"path": "solution.py", "content": GOOD_CODE}], "claims": []}
    ),
    "bogus_status": lambda s, u: coder_json(u, status="done"),
    "missing_claims": lambda s, u: json.dumps(
        {"task_id": task_id_from(u), "status": "ok", "artifacts": [{"path": "solution.py", "content": GOOD_CODE}]}
    ),
    "path_escape": lambda s, u: coder_json(u, path="../escape.py"),
    "wrong_output_path": lambda s, u: coder_json(u, path="other.py"),
    "ok_but_no_artifact": lambda s, u: json.dumps(
        {"task_id": task_id_from(u), "status": "ok", "artifacts": [], "claims": []}
    ),
    "self_reported_failure": lambda s, u: coder_json(u, status="failed"),
    "syntax_error": lambda s, u: coder_json(u, content="def add(a, b)\n    return a + b\n"),
    "fabricated_evidence": lambda s, u: coder_json(
        u, claims=[{"text": "tests pass", "evidence_ref": "test:run-17"}]
    ),
}


class PlantedFaultTests(unittest.TestCase):
    def test_control_valid_output_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp, good_responder)
            reply = core.handle(TASK)
            self.assertEqual(reply.state, "done", reply.text)

    def test_a_file_left_by_an_earlier_task_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp, good_responder)
            self.assertEqual(core.handle(TASK).state, "done")  # leaves a good solution.py behind
            # A claim is included, so the result is not refused just for being empty.
            core.models = ScriptedModel(lambda s, u: json.dumps(
                {"task_id": task_id_from(u), "status": "ok", "artifacts": [],
                 "claims": [{"text": "add is written", "evidence_ref": None}]}
            ))
            reply = core.handle(TASK)
            self.assertEqual(reply.state, "failed", reply.text)
            self.assertNotIn("I wrote", reply.text)

    def test_planted_faults_are_rejected(self):
        rejected = []
        for name, responder in PLANTED.items():
            with tempfile.TemporaryDirectory() as tmp:
                core, _ = make_core(tmp, responder)
                reply = core.handle(TASK)
                if reply.state != "done":
                    rejected.append(name)
                else:
                    print(f"NOT REJECTED: {name}")
        print(f"\nplanted faults rejected: {len(rejected)} of {len(PLANTED)}")
        self.assertGreaterEqual(len(rejected), 9)
        self.assertEqual(len(rejected), len(PLANTED))


if __name__ == "__main__":
    unittest.main()
