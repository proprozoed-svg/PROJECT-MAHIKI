"""Consent gate for sensitive memories (health, money) and credential refusal.

Synthetic facts only. The keyword detector is a list, so these tests prove the gate
works on the listed words, not that every sensitive fact is caught.
"""
import unittest

from mahiki.memory import CredentialRefused, Memory, classify

HEALTH = "Dr Rao says my blood pressure is high"
MONEY = "My salary is 45000 rupees a month"


class ClassifyTests(unittest.TestCase):
    def test_health_and_money_detected(self):
        self.assertEqual(classify(HEALTH), "health")
        self.assertEqual(classify(MONEY), "money")
        self.assertEqual(classify("I owe Ravi 500 rs"), "money")

    def test_harmless_facts_not_sensitive(self):
        self.assertIsNone(classify("My exam is on March 3 in physics"))
        self.assertIsNone(classify("Galaxy J6 has 4 GB RAM"))
        self.assertIsNone(classify("I prefer short answers with bullets"))

    def test_credentials_detected(self):
        self.assertEqual(classify("my wifi password is blueberry1"), "credential")
        self.assertEqual(classify("bank PIN 4321"), "credential")  # credential wins over money
        self.assertEqual(classify("key sk-abcdef1234567890XYZ"), "credential")
        self.assertEqual(classify("token a8Fk29dLmQz7Xp0RwTy3"), "credential")


class ConsentGateTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_health_fact_is_held_not_stored(self):
        e = self.m.write(HEALTH, source="user", author="user")
        self.assertEqual(e.status, "pending_consent")
        self.assertEqual(self.m.recall("blood pressure"), [])
        self.assertEqual(self.m.candidates(), [])
        self.assertEqual([p.text for p in self.m.pending()], [HEALTH])

    def test_money_fact_held_even_from_trusted_user(self):
        self.assertEqual(self.m.write(MONEY, "user", "user").status, "pending_consent")
        self.assertEqual(self.m.recall("salary rupees"), [])

    def test_yes_stores_it_and_recall_works(self):
        e = self.m.write(MONEY, "user", "user")
        self.assertTrue(self.m.consent(e.id, approved=True))
        hit = self.m.recall("salary rupees")
        self.assertEqual([x.text for x in hit], [MONEY])
        self.assertEqual(hit[0].status, "accepted")
        self.assertEqual(self.m.pending(), [])

    def test_no_deletes_the_held_text(self):
        e = self.m.write(HEALTH, "user", "user")
        self.assertTrue(self.m.consent(e.id, approved=False))
        self.assertEqual(self.m.count(), 0)
        self.assertEqual(self.m.pending(), [])

    def test_consent_on_unknown_or_already_decided_id_is_a_no_op(self):
        self.assertFalse(self.m.consent(999, approved=True))
        e = self.m.write(HEALTH, "user", "user")
        self.m.consent(e.id, approved=True)
        self.assertFalse(self.m.consent(e.id, approved=False))
        self.assertEqual(len(self.m.recall("blood pressure")), 1)

    def test_yes_from_web_source_still_needs_second_source(self):
        e = self.m.write(HEALTH, source="web:site-a", author="web")
        self.assertEqual(e.status, "pending_consent")
        self.m.consent(e.id, approved=True)
        self.assertEqual(self.m.recall("blood pressure"), [])
        self.assertEqual(len(self.m.candidates()), 1)

    def test_approver_yes_at_write_time_stores_now(self):
        seen = []

        def approver(task, tool, args):
            seen.append((task, tool, args["category"]))
            return True

        e = self.m.write(HEALTH, "user", "user", approver=approver)
        self.assertEqual(e.status, "accepted")
        self.assertEqual(seen, [("memory", "memory.write", "health")])
        self.assertEqual(len(self.m.recall("blood pressure")), 1)

    def test_approver_without_explicit_true_holds(self):
        for answer in (None, False, "yes", 1):
            with self.subTest(answer=answer):
                e = self.m.write(MONEY, "user", "user", approver=lambda *a, _x=answer: _x)
                self.assertEqual(e.status, "pending_consent")
        self.assertEqual(self.m.recall("salary rupees"), [])

    def test_harmless_fact_never_asks_approver(self):
        called = []
        e = self.m.write("Galaxy J6 has 4 GB RAM", "user", "user", approver=lambda *a: called.append(a) or True)
        self.assertEqual(e.status, "accepted")
        self.assertEqual(called, [])

    def test_accept_cannot_bypass_consent(self):
        e = self.m.write(HEALTH, "user", "user")
        self.m.accept(e.id)
        self.assertEqual(self.m.recall("blood pressure"), [])
        self.assertEqual(len(self.m.pending()), 1)

    def test_promotion_never_touches_held_rows(self):
        held = self.m.write(HEALTH, "user", "user")
        # Same text from two web sources must not promote the held row.
        self.m.write(HEALTH, source="web:a", author="web")
        self.m.write(HEALTH, source="web:b", author="web")
        self.assertEqual(self.m.recall("blood pressure"), [])
        self.assertIn(held.id, [p.id for p in self.m.pending()])
        self.assertEqual(self.m.candidates(), [])

    def test_merge_source_ignores_held_row(self):
        held = self.m.write(HEALTH, "user", "user")
        self.m.merge_source(held.id, "web:a")
        self.m.merge_source(held.id, "web:b")
        self.assertEqual(self.m.candidates(), [])
        self.assertEqual(self.m.recall("blood pressure"), [])


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_credential_refused_and_nothing_stored(self):
        with self.assertRaises(CredentialRefused):
            self.m.write("my wifi password is blueberry1", "user", "user")
        self.assertEqual(self.m.count(), 0)

    def test_credential_refused_even_with_approver_yes(self):
        with self.assertRaises(CredentialRefused):
            self.m.write("my wifi password is blueberry1", "user", "user", approver=lambda *a: True)
        self.assertEqual(self.m.count(), 0)

    def test_existing_gate_still_works(self):
        e = self.m.write("My exam is on March 3", "user", "user")
        self.assertEqual(e.status, "accepted")
        self.assertEqual(self.m.recall("exam march")[0].text, "My exam is on March 3")


if __name__ == "__main__":
    unittest.main()
