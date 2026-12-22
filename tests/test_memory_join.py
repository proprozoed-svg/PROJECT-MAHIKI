"""The consent gate (#38) and 'I'm not sure' mode (#41) together: a guest never sees an owner's unsure fact."""
import tempfile
import unittest

from mahiki.memory import CONFIDENCE_UNTRUSTED, Memory
from tests.support import good_responder, make_core

FACT = "my doctor moved the thyroid test to Monday"


class GuestAfterOwner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.memory = Memory()
        self.addCleanup(self.memory.close)
        self.seen = []
        self.answer = None

        def model(system, user):
            self.seen.append(user)
            return self.answer or good_responder(system, user)

        self.core, _ = make_core(tmp.name, model)
        self.core.memory = self.memory
        self.fact = self.memory.write(FACT, source="web:clinic", author="web")
        self.assertTrue(self.memory.consent(self.fact.id, True))  # a health fact waits for the owner's yes
        self.memory.accept(self.fact.id)
        self.assertEqual(self.memory.provenance(self.fact.id).confidence, CONFIDENCE_UNTRUSTED)
        owner = self.core.handle("when is the thyroid test")
        self.assertIn(FACT, owner.text)  # the owner does get it, marked as not sure
        self.assertIn("Not sure", owner.text)

    def test_the_owners_last_unsure_fact_is_not_in_a_guests_reply_or_prompt(self):
        reply = self.core.handle("when is the thyroid test", speaker="guest")
        self.assertNotIn("thyroid test to Monday", reply.text)
        self.assertNotIn("Not sure", reply.text)
        self.assertNotIn("web:clinic", reply.text + self.seen[-1])
        self.assertNotIn(FACT, self.seen[-1])

    def test_a_guest_who_guesses_the_fact_is_not_told_that_it_is_stored(self):
        self.core._words = lambda *a: f"You said: {FACT}"  # the answer repeats the guest's own guess
        reply = self.core.handle(f"is it true that {FACT}", speaker="guest")
        self.assertEqual(reply.text, f"You said: {FACT}")  # no 'I only have ... from web:clinic' in front

    def test_a_guests_turn_does_not_drop_the_owners_warning(self):
        self.core.handle("tell me a joke", speaker="guest")
        self.core._words = lambda *a: FACT
        self.assertIn("Not sure", self.core.handle("tell me a joke").text)

    def test_nothing_is_carried_over_when_the_turn_breaks_before_recall(self):
        self.core.model_for = lambda name: (_ for _ in ()).throw(RuntimeError("no model"))
        reply = self.core.handle("hello there", speaker="guest")
        self.assertEqual(reply.state, "failed")
        self.assertNotIn(FACT, reply.text)
        self.assertNotIn(FACT, self.core.handle("hello there").text)  # the owner's own next turn is clean too


if __name__ == "__main__":
    unittest.main()
