"""'I'm not sure' mode: a recalled fact below the confidence bar is not stated as fact, and the reply shows its source.
Local only: no extra model call. Scripted model; these prove the wiring, not model quality."""
import tempfile
import unittest

from mahiki.core import Core
from mahiki.memory import CONFIDENCE_CONFIRMED, CONFIDENCE_UNTRUSTED, UNSURE_BELOW_DEFAULT, Memory, load_unsure_below
from tests.support import good_responder, make_core


class ThresholdTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_default_bar_flags_untrusted_but_not_confirmed(self):
        untrusted = self.m.write("the exam moved to May", source="web:news", author="web")
        self.m.accept(untrusted.id)  # the user said OK, but confidence stays at the untrusted score
        confirmed = self.m.write("the lab is on floor two", source="a", author="web")
        self.m.merge_source(confirmed.id, "b")
        self.assertLess(CONFIDENCE_UNTRUSTED, UNSURE_BELOW_DEFAULT)
        self.assertGreaterEqual(CONFIDENCE_CONFIRMED, UNSURE_BELOW_DEFAULT)
        self.assertTrue(self.m.provenance(untrusted.id).unsure(UNSURE_BELOW_DEFAULT))
        self.assertFalse(self.m.provenance(confirmed.id).unsure(UNSURE_BELOW_DEFAULT))

    def test_bar_is_strict_less_than(self):
        e = self.m.write("my bus is at 7", source="user", author="user")
        self.assertFalse(e.unsure(1.0))  # 1.0 is not below 1.0
        self.assertTrue(e.unsure(1.01))

    def test_config_parser(self):
        self.assertEqual(load_unsure_below(None), UNSURE_BELOW_DEFAULT)
        self.assertEqual(load_unsure_below("  "), UNSURE_BELOW_DEFAULT)
        self.assertEqual(load_unsure_below("0.75"), 0.75)
        self.assertEqual(load_unsure_below("0"), 0.0)
        for bad in ("high", "1.5", "-0.1", "nan?"):
            with self.assertRaises(ValueError, msg=bad):
                load_unsure_below(bad)

    def test_core_refuses_out_of_range_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            core, _ = make_core(tmp)
            with self.assertRaises(ValueError):
                Core(core.store, core.gateway, core.models, unsure_below=2.0)


class UncertainAnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.seen = []
        self.calls = 0
        self.memory = Memory()

        def capture(system, user):
            self.calls += 1
            self.seen.append(user)
            return good_responder(system, user)

        self.core, _ = make_core(self.tmp.name, capture)
        self.core.memory = self.memory

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def untrusted_accepted(self, text="the exam moved to May", source="web:news"):
        e = self.memory.write(text, source=source, author="web")
        self.memory.accept(e.id)
        return e

    def test_low_confidence_fact_is_flagged_in_prompt_not_stated(self):
        self.untrusted_accepted()
        self.core.handle("when is the exam")
        prompt = self.seen[-1]
        self.assertIn("Unsure facts", prompt)
        self.assertIn("do not state these as fact", prompt)
        self.assertNotIn("Known facts (accepted", prompt)

    def test_reply_says_not_sure_and_shows_source_and_confidence(self):
        self.untrusted_accepted()
        reply = self.core.handle("when is the exam")
        self.assertIn("Not sure about this part", reply.text)
        self.assertIn("the exam moved to May", reply.text)
        self.assertIn("from web:news", reply.text)
        self.assertIn("confidence 40%", reply.text)

    def test_confident_fact_gets_no_note(self):
        self.memory.write("my exam is on March 3", source="user", author="user")
        reply = self.core.handle("when is my exam in march")
        self.assertNotIn("Not sure", reply.text)
        self.assertIn("Known facts (accepted", self.seen[-1])
        self.assertNotIn("Unsure facts", self.seen[-1])

    def test_mixed_hits_split_correctly(self):
        self.memory.write("my exam is on March 3", source="user", author="user")
        self.untrusted_accepted("the exam hall is block C")
        reply = self.core.handle("exam hall march")
        self.assertIn("Known facts (accepted", self.seen[-1])
        self.assertIn("Unsure facts", self.seen[-1])
        self.assertIn("the exam hall is block C", reply.text)
        self.assertNotIn("my exam is on March 3\"", reply.text)

    def test_no_extra_model_call(self):
        self.untrusted_accepted()
        self.core.handle("when is the exam")
        self.assertEqual(self.calls, 1)

    def test_threshold_config_changes_the_outcome(self):
        self.memory.write("my exam is on March 3", source="user", author="user")
        self.core.unsure_below = 0.0  # mode off: nothing is unsure
        self.core.handle("when is my exam in march")
        self.assertNotIn("Unsure facts", self.seen[-1])
        self.core.unsure_below = 1.0  # strictest bar: a user fact at exactly 1.0 is not below it
        reply = self.core.handle("when is my exam in march")
        self.assertNotIn("Not sure", reply.text)

    def test_stricter_threshold_flags_confirmed_fact(self):
        e = self.memory.write("the lab is on floor two", source="a", author="web")
        self.memory.merge_source(e.id, "b")
        self.core.unsure_below = 0.9  # confirmed facts sit at 80%, so now they are unsure
        reply = self.core.handle("where is the lab floor")
        self.assertIn("Not sure about this part", reply.text)
        self.assertIn("below my 90% bar", reply.text)

    def test_why_command_still_works_with_flagged_facts(self):
        self.untrusted_accepted()
        self.core.handle("when is the exam")
        self.assertIn("the exam moved to May", self.core.handle("why did you remember").text)


if __name__ == "__main__":
    unittest.main()
