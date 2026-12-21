"""Tests for the gap fixes from the self-review: independent sources, forget, one trial call, stemming, staleness."""
import tempfile
import unittest
from pathlib import Path

from mahiki.memory import STALE_AFTER_S, Memory
from mahiki.resilience import CircuitBreaker
from mahiki.skills import SkillRegistry, stem
from tests.support import approve_all, good_responder, make_core

SKILL = "---\nname: python-tests\ndescription: unit tests\ntriggers: unittest, test\n---\nbody\n"


class IndependentSourceTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_two_sites_of_the_same_type_are_not_enough(self):
        self.m.write("Galaxy J6 has 4 GB RAM", source="web:site-a", author="web")
        self.m.write("Galaxy J6 has 4 GB RAM", source="web:site-b", author="web")
        self.assertEqual(self.m.recall("galaxy RAM"), [])

    def test_two_different_types_are_enough(self):
        self.m.write("Galaxy J6 has 4 GB RAM", source="web:site-a", author="web")
        self.m.write("Galaxy J6 has 4 GB RAM", source="specialist:study", author="study")
        self.assertEqual(len(self.m.recall("galaxy RAM")), 1)


class ForgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core, _ = make_core(self.tmp.name, good_responder)
        self.core.memory = Memory()

    def tearDown(self):
        self.core.memory.close()
        self.tmp.cleanup()

    def test_forget_removes_a_saved_fact(self):
        saved = self.core.handle("remember my exam is on March 3")
        entry_id = int(saved.text.split("#")[1].rstrip(").") if "#" in saved.text else 0)
        self.assertGreater(entry_id, 0)
        reply = self.core.handle(f"forget #{entry_id}")
        self.assertEqual(reply.state, "done")
        self.assertEqual(self.core.memory.recall("exam march"), [])

    def test_forget_unknown_id_is_rejected(self):
        reply = self.core.handle("forget #999")
        self.assertEqual(reply.state, "rejected")


class StalenessTests(unittest.TestCase):
    def test_old_facts_are_flagged_stale(self):
        now = [1_000_000.0]
        m = Memory(clock=lambda: now[0])
        m.write("My exam is on March 3", source="user", author="user")
        self.assertFalse(m.recall("exam march")[0].stale)
        now[0] += STALE_AFTER_S + 1
        hit = m.recall("exam march")[0]
        self.assertTrue(hit.stale)
        m.close()

    def test_stale_hint_reaches_the_prompt(self):
        now = [1_000_000.0]
        m = Memory(clock=lambda: now[0])
        m.write("My exam is on March 3", source="user", author="user")
        now[0] += STALE_AFTER_S + 1
        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp, good_responder)
            core.memory = m
            self.assertIn("STALE", core._extra("exam march"))
        m.close()


class HalfOpenTests(unittest.TestCase):
    def test_exactly_one_trial_call_while_half_open(self):
        now = [0.0]
        b = CircuitBreaker("local", failure_threshold=1, reset_after_s=10, clock=lambda: now[0])
        b.record_failure()
        self.assertFalse(b.allow())
        now[0] = 11
        self.assertTrue(b.allow())  # the one trial
        self.assertFalse(b.allow())  # no second trial while it is in flight
        self.assertFalse(b.allow())

    def test_trial_success_closes_and_reopens_traffic(self):
        now = [0.0]
        b = CircuitBreaker("local", failure_threshold=1, reset_after_s=10, clock=lambda: now[0])
        b.record_failure()
        now[0] = 11
        b.allow()
        b.record_success()
        self.assertEqual(b.state, "closed")
        self.assertTrue(b.allow())
        self.assertTrue(b.allow())

    def test_trial_failure_reopens_and_frees_the_flag_for_later(self):
        now = [0.0]
        b = CircuitBreaker("local", failure_threshold=1, reset_after_s=10, clock=lambda: now[0])
        b.record_failure()
        now[0] = 11
        b.allow()
        b.record_failure()
        self.assertEqual(b.state, "open")
        self.assertFalse(b.allow())
        now[0] = 22
        self.assertTrue(b.allow())


class StemmingTests(unittest.TestCase):
    def test_stem_strips_common_suffixes(self):
        self.assertEqual(stem("unittests"), "unittest")
        self.assertEqual(stem("testing"), "test")
        self.assertEqual(stem("tested"), "test")
        self.assertEqual(stem("add"), "add")  # too short to strip safely

    def test_plural_and_inflected_goals_match_skill_triggers(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "python-tests.md").write_text(SKILL)
            approvals = d / "approvals.json"
            approve_all(d, approvals)
            reg = SkillRegistry(d, approvals=approvals)
            self.assertEqual([s.name for s in reg.select("write unittests for add")], ["python-tests"])
            self.assertEqual([s.name for s in reg.select("I am testing the parser")], ["python-tests"])
            self.assertEqual(reg.select("explain gravity"), [])


if __name__ == "__main__":
    unittest.main()
