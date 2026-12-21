import json
import unittest

from mahiki.contracts import ContractError, parse_result
from mahiki.specialists import parse_model_text

TID = "task-1"


def valid(**over):
    obj = {"task_id": TID, "status": "ok", "artifacts": [], "claims": [], "self_report": ""}
    obj.update(over)
    return obj


class ContractTests(unittest.TestCase):
    def test_valid_result_parses(self):
        r = parse_result(valid(claims=[{"text": "x", "evidence_ref": None}]), TID)
        self.assertEqual(r.status, "ok")
        self.assertIsNone(r.claims[0].evidence_ref)

    def test_wrong_task_id_rejected(self):
        with self.assertRaises(ContractError):
            parse_result(valid(task_id="other"), TID)

    def test_bad_status_rejected(self):
        with self.assertRaises(ContractError):
            parse_result(valid(status="done"), TID)

    def test_missing_claims_rejected(self):
        obj = valid()
        del obj["claims"]
        with self.assertRaises(ContractError):
            parse_result(obj, TID)

    def test_artifact_needs_string_fields(self):
        with self.assertRaises(ContractError):
            parse_result(valid(artifacts=[{"path": 3, "content": "x"}]), TID)

    def test_prose_is_not_a_result(self):
        with self.assertRaises(ContractError):
            parse_model_text("Sure, here you go.", TID)

    def test_json_inside_code_fence_is_found(self):
        text = "```json\n" + json.dumps(valid()) + "\n```"
        self.assertEqual(parse_model_text(text, TID).status, "ok")


if __name__ == "__main__":
    unittest.main()
