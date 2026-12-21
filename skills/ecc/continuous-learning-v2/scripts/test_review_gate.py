"""Tests for the instinct review gate in instinct-cli.py.

An instinct applies (evolve, export, promote) only when its frontmatter says
``review: approved``. Missing or other values count as pending.

Run: python3 -m pytest scripts/test_review_gate.py -q
"""

import importlib.util
import os

_spec = importlib.util.spec_from_file_location(
    "instinct_cli",
    os.path.join(os.path.dirname(__file__), "instinct-cli.py"),
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

is_reviewed = _mod.is_reviewed
_reviewed = _mod._reviewed
_set_review_approved = _mod._set_review_approved
parse_instinct_file = _mod.parse_instinct_file

PENDING_YAML = """\
---
id: test-instinct
trigger: "when writing tests"
confidence: 0.7
domain: testing
source: "session-observation"
---

# Test Instinct

## Action
Write a failing test first.
"""


def test_missing_review_is_pending():
    assert not is_reviewed({"id": "x"})
    assert _reviewed([{"id": "x"}]) == []


def test_pending_values_are_not_approved():
    for value in ["pending", "pending_review", "", "yes", "true"]:
        assert not is_reviewed({"review": value}), value


def test_only_approved_passes_the_gate():
    items = [{"id": "a", "review": "approved"}, {"id": "b", "review": "pending"}, {"id": "c"}]
    assert [i["id"] for i in _reviewed(items)] == ["a"]


def test_approval_is_case_and_space_tolerant():
    assert is_reviewed({"review": "  Approved "})


def test_set_review_approved_inserts_field_in_frontmatter():
    out = _set_review_approved(PENDING_YAML)
    insts = parse_instinct_file(out)
    assert len(insts) == 1
    assert insts[0]["review"] == "approved"
    assert insts[0]["id"] == "test-instinct"
    assert "## Action" in out  # body untouched


def test_set_review_approved_replaces_existing_pending_field():
    text = PENDING_YAML.replace("source:", "review: pending\nsource:")
    out = _set_review_approved(text)
    insts = parse_instinct_file(out)
    assert insts[0]["review"] == "approved"
    assert out.count("review:") == 1


def test_set_review_approved_is_idempotent():
    once = _set_review_approved(PENDING_YAML)
    assert _set_review_approved(once) == once
