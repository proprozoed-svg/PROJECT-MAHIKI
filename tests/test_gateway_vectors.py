"""Shared gateway conformance vectors, checked by Python here and by rust/gateway-core in Rust.

Also checks that tests/vectors/gateway_decisions.json is exactly what tests/gateway_vectors.py generates.
"""
import importlib.util
import json
import unittest
from pathlib import Path

from mahiki.gateway_decision import Tool, decide
from tests.gateway_vectors import VECTOR_FILE, call_from_json, registry_from_json, render

POLICY_VECTOR_FILE = Path(__file__).resolve().parent / "vectors" / "policy_decisions.json"

ROOT = Path(__file__).resolve().parent.parent


class GatewayVectors(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(VECTOR_FILE.read_text(encoding="utf-8"))
        self.registry = registry_from_json(self.data["registry"])

    def test_file_matches_generator(self):
        self.assertEqual(VECTOR_FILE.read_text(encoding="utf-8"), render())

    def test_every_vector_passes_python(self):
        self.assertGreaterEqual(len(self.data["cases"]), 40)
        for case in self.data["cases"]:
            with self.subTest(case=case["id"]):
                got = decide(self.registry, call_from_json(case))
                self.assertEqual(got.kind, case["expect"]["decision"])
                self.assertEqual(got.reason, case["expect"]["reason"])

    def test_all_four_decisions_are_covered(self):
        kinds = {c["expect"]["decision"] for c in self.data["cases"]}
        self.assertEqual(kinds, {"allow", "dry_run", "ask", "deny"})

    def test_registry_tiers_are_in_range(self):
        for name, tool in self.registry.items():
            self.assertIsInstance(tool, Tool)
            self.assertIn(tool.tier, (0, 1, 2, 3), name)


class GatewayDecisionRules(unittest.TestCase):
    """Small direct checks that do not depend on the vector file."""

    def setUp(self):
        self.registry = {"fs.read": Tool("fs.read", 0, True), "fs.delete": Tool("fs.delete", 3, True)}

    def test_unknown_tool_is_denied_even_when_granted(self):
        from mahiki.gateway_decision import Call
        got = decide(self.registry, Call("nope", frozenset({"nope"})))
        self.assertEqual((got.kind, got.reason), ("deny", "unknown tool"))

    def test_grant_is_not_widened_by_approval(self):
        from mahiki.gateway_decision import Call
        got = decide(self.registry, Call("fs.delete", frozenset({"fs.read"}), approved=True))
        self.assertEqual(got.kind, "deny")

    def test_tier3_never_allowed_without_approval(self):
        from mahiki.gateway_decision import Call
        got = decide(self.registry, Call("fs.delete", frozenset({"fs.delete"})))
        self.assertEqual(got.kind, "ask")


@unittest.skipUnless(importlib.util.find_spec("mahiki.policy"), "policy.py (PR #16) is not on this branch")
class PolicyVectors(unittest.TestCase):
    """Runs only where mahiki/policy.py exists. Regenerate with tests/policy_vectors_gen.py on that branch."""

    def test_policy_vectors_are_present_and_well_formed(self):
        data = json.loads(POLICY_VECTOR_FILE.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data["cases"]), 60)
        for case in data["cases"]:
            self.assertIn(case["expect"]["decision"], ("allow", "ask", "deny"))


@unittest.skipUnless(importlib.util.find_spec("mahiki.limits") and importlib.util.find_spec("mahiki.policy"),
                     "PR #16 code (policy.py, limits.py) is not on this branch")
class PrPolicyFileAndLimitVectors(unittest.TestCase):
    """Where PR #16 is on the path, the two generated files must match a fresh run of the real code."""

    def test_policy_file_validation_matches_policy_py(self):
        from tests.ehthjd_vectors_gen import build_policy_file_vectors
        path = VECTOR_FILE.parent / "policy_file_validation.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), json.loads(json.dumps(build_policy_file_vectors())))

    def test_rate_limits_match_limits_py(self):
        from tests.ehthjd_vectors_gen import build_limit_vectors
        path = VECTOR_FILE.parent / "rate_limits.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), json.loads(json.dumps(build_limit_vectors())))


if __name__ == "__main__":
    unittest.main()
