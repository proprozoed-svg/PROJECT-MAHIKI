"""Compaction with a stable prefix, and skills loaded on demand."""
import tempfile
import unittest
from pathlib import Path

from mahiki.context import ChatSession
from mahiki.core import Core
from mahiki.skills import MAX_SKILL_CHARS, MAX_SKILLS_PER_TASK, SkillRegistry
from mahiki.specialists import CoderSpecialist
from tests.support import approve_all, good_responder, make_core

SKILL_TESTS = """---
name: python-tests
description: how to write small unittest files
triggers: test, unittest
---
ALWAYS-USE-UNITTEST-BODY
"""


class CompactionTests(unittest.TestCase):
    def test_under_budget_keeps_everything(self):
        s = ChatSession(budget_chars=1000, keep_last=2)
        s.add("user", "hi")
        s.add("assistant", "hello")
        self.assertEqual(s.summary, [])
        self.assertEqual(len(s.turns), 2)

    def test_over_budget_folds_oldest_and_keeps_recent(self):
        s = ChatSession(budget_chars=120, keep_last=2, summary_chars=300)
        for i in range(10):
            s.add("user", f"message number {i} " + "x" * 30)
        self.assertLessEqual(s.size(), 120 + 300)
        self.assertEqual(len(s.turns), 2)
        self.assertIn("message number 8", s.render())  # most recent fold is kept as a note
        self.assertIn("message number 9", s.render())  # newest turn kept in full

    def test_summary_is_bounded_and_drops_oldest_first(self):
        s = ChatSession(budget_chars=50, keep_last=1, summary_chars=200)
        for i in range(200):
            s.add("user", f"long message {i} " + "y" * 80)
        self.assertLessEqual(s._summary_chars(), 200)
        self.assertIn("long message 198", s.render())
        self.assertNotIn("long message 0 ", s.render())

    def test_render_empty_when_no_history(self):
        self.assertEqual(ChatSession().render(), "")


class StablePrefixTests(unittest.TestCase):
    def test_system_prefix_is_identical_across_tasks_with_different_history(self):
        req_a = Core.request_for("t1", "tr1", "coder", "write a python function add")
        req_b = Core.request_for("t2", "tr2", "coder", "fix the bug in parse")
        sys_a, user_a = CoderSpecialist().prompt(req_a, "RULES", "history A")
        sys_b, user_b = CoderSpecialist().prompt(req_b, "RULES", "history B and a skill")
        self.assertEqual(sys_a, sys_b)
        self.assertNotIn("history A", sys_a)
        self.assertIn("history A", user_a)


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "python-tests.md").write_text(SKILL_TESTS)
        (self.dir / "cooking.md").write_text("---\nname: cooking\ndescription: food\ntriggers: recipe\n---\nbody\n")
        self.approvals = self.dir / "approvals.json"  # not .md, so the index ignores it
        approve_all(self.dir, self.approvals)

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_reads_only_metadata_and_selects_by_trigger(self):
        reg = SkillRegistry(self.dir, approvals=self.approvals)
        self.assertEqual({s.name for s in reg.skills}, {"python-tests", "cooking"})
        self.assertEqual([s.name for s in reg.select("write a unittest for add")], ["python-tests"])
        self.assertEqual(reg.select("what is a verb"), [])

    def test_body_loaded_without_front_matter(self):
        reg = SkillRegistry(self.dir, approvals=self.approvals)
        skill = reg.select("add a test")[0]
        self.assertEqual(reg.body(skill), "ALWAYS-USE-UNITTEST-BODY")

    def test_selection_is_capped(self):
        for i in range(10):
            (self.dir / f"extra{i}.md").write_text(f"---\nname: e{i}\ntriggers: test\n---\nb\n")
        approve_all(self.dir, self.approvals)
        self.assertEqual(len(SkillRegistry(self.dir, approvals=self.approvals).select("test")), MAX_SKILLS_PER_TASK)

    def test_body_is_capped(self):
        (self.dir / "big.md").write_text("---\nname: big\ntriggers: huge\n---\n" + "z" * (MAX_SKILL_CHARS * 2))
        approve_all(self.dir, self.approvals)
        reg = SkillRegistry(self.dir, approvals=self.approvals)
        big = [s for s in reg.skills if s.name == "big"][0]
        self.assertEqual(len(reg.body(big)), MAX_SKILL_CHARS)

    def test_missing_directory_means_no_skills(self):
        self.assertEqual(SkillRegistry(self.dir / "nope").skills, [])

    def test_triggered_skill_reaches_the_specialist_prompt_only_when_matched(self):
        seen = []

        def capture(system, user):
            seen.append(user)
            return good_responder(system, user)

        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp, capture)
            core.skills = SkillRegistry(self.dir, approvals=self.approvals)
            core.handle("write a unittest for add")
            core.handle("fix the bug in parse")
        self.assertIn("ALWAYS-USE-UNITTEST-BODY", seen[0])
        self.assertNotIn("ALWAYS-USE-UNITTEST-BODY", seen[1])


class CoreIntegrationTests(unittest.TestCase):
    def test_history_reaches_later_tasks_and_is_compacted(self):
        seen = []

        def capture(system, user):
            seen.append(user)
            return good_responder(system, user)

        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp, capture)
            core.session = ChatSession(budget_chars=200, keep_last=2)
            core.handle("explain photosynthesis first thing")
            for i in range(5):
                core.handle(f"explain topic {i} " + "padding " * 10)
        self.assertNotIn("Earlier in this chat", seen[0])  # first task: no history yet
        self.assertIn("Earlier in this chat (compacted)", seen[-1])
        self.assertIn("photosynthesis", seen[-1])  # folded into a note, not dropped


if __name__ == "__main__":
    unittest.main()
