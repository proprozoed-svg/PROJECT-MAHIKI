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


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_consent_needs_real_bool(self):
        e = self.m.write(HEALTH, "user", "user")
        for bad in ("no", 0, [0], None):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                self.m.consent(e.id, bad)
        self.assertEqual(self.m.recall("blood pressure"), [])
        self.assertEqual(len(self.m.pending()), 1)

    def test_one_site_with_pipe_counts_once(self):
        self.m.write("The school moved to Pune", "web:a", "web")
        self.m.write("The school moved to Pune", "web:a|x", "web")
        self.assertEqual(self.m.recall("school Pune"), [])

    def test_unrelated_hindi_facts_do_not_confirm_each_other(self):
        self.m.write("call 555 रवि मेरा भाई है", "web:a", "web")
        self.m.write("call 555 यह झूठ है", "web:b", "web")
        self.assertEqual(self.m.recall("call 555"), [])
        self.assertEqual(len(self.m.candidates()), 2)

    def test_long_text_refused_fast(self):
        with self.assertRaises(ValueError):
            self.m.write("a" * 40000, "web:a", "web")

    def test_approver_is_shown_the_text(self):
        seen = []
        self.m.write(MONEY, "user", "user", approver=lambda t, tool, args: seen.append(args) or True)
        self.assertEqual(seen[0]["text"], MONEY)

    def test_sensitive_fact_from_merge_source_is_ignored(self):
        e = self.m.write(MONEY, "user", "user")
        self.m.consent(e.id, approved=True)
        self.m.merge_source(e.id, "web:c")
        self.assertEqual(self.m.candidates(), [])
        self.assertEqual(len(self.m.recall("salary rupees")), 1)

    def test_per_site_cap_on_held_facts(self):
        for i in range(12):
            try:
                self.m.write(f"I owe Ravi {i} rs", "web:evil", "web")
            except ValueError:
                pass
        self.assertEqual(len(self.m.pending()), 10)

    def test_same_held_fact_queues_once(self):
        for _ in range(5):
            self.m.write(HEALTH, "web:evil", "web")
        self.assertEqual(len(self.m.pending()), 1)

    def test_database_file_is_owner_only(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "m.db")
        m = Memory(path)
        m.write("Galaxy J6 has 4 GB RAM", "user", "user")
        m.close()
        self.assertEqual(os.stat(path).st_mode & 0o077, 0)


class OwnerOnlyTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_non_owner_cannot_answer(self):
        e = self.m.write(HEALTH, "user", "user")
        for who in ("web", "merged", "guest", ""):
            with self.subTest(who=who), self.assertRaises(PermissionError):
                self.m.consent(e.id, True, answered_by=who)
        self.assertEqual(len(self.m.pending()), 1)
        self.assertEqual(self.m.recall("blood pressure"), [])

    def test_owner_can_answer(self):
        e = self.m.write(HEALTH, "user", "user")
        self.assertTrue(self.m.consent(e.id, True, answered_by="user"))
        self.assertEqual(len(self.m.recall("blood pressure")), 1)


class CorrectionAndGuestTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from mahiki.adapters import ScriptedModel
        from mahiki.core import Core
        from mahiki.gateway import ToolGateway
        from mahiki.store import TaskStore
        self.m = Memory()
        d = tempfile.mkdtemp()
        self.session = None
        self.core_factory = lambda session=None: Core(
            TaskStore(os.path.join(d, "t.db")),
            ToolGateway(os.path.join(d, "box"), audit_path=os.path.join(d, "audit.jsonl")),
            ScriptedModel(lambda s, u: "x"), memory=self.m, session=session,
        )

    def tearDown(self):
        self.m.close()

    def test_held_correction_reply_says_yes_or_no(self):  # G07
        self.m.write("My favourite number is 1234", "user", "user")
        reply = self.core_factory().handle("correct #1 to my bank balance is 5000 units")
        self.assertIn("'yes #", reply.text)
        self.assertIn("'no #", reply.text)

    def test_yes_on_held_correction_supersedes_the_old_wording(self):  # G05
        old = self.m.write("My favourite number is 1234", "user", "user")
        self.core_factory().handle(f"correct #{old.id} to my bank balance is 5000 units")
        held = self.m.pending()[0]
        self.assertTrue(self.m.consent(held.id, True))
        self.assertEqual([x.text for x in self.m.recall("bank balance")], ["my bank balance is 5000 units"])
        self.assertEqual(self.m.recall("favourite number"), [])

    def test_no_leaves_no_history_text(self):  # G06
        import sqlite3  # noqa: F401
        e = self.m.write("My bank balance is 5000 units", "user", "user")
        self.m.consent(e.id, False)
        dump = "\n".join(self.m.db.iterdump())
        self.assertNotIn("5000", dump)
        self.assertEqual(self.m.count(), 0)

    def test_guest_turn_gets_no_owner_history(self):  # G08
        from mahiki.context import ChatSession
        session = ChatSession()
        session.add("user", "my private remark about the summer")
        core = self.core_factory(session=session)
        self.assertIn("summer", core._extra("what do I like", "user"))
        self.assertNotIn("summer", core._extra("what do I like", "guest"))


class RoundFourTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from mahiki.adapters import ScriptedModel
        from mahiki.core import Core
        from mahiki.gateway import ToolGateway
        from mahiki.store import TaskStore
        self.m = Memory()
        d = tempfile.mkdtemp()
        self.core_factory = lambda session=None: Core(
            TaskStore(os.path.join(d, "t.db")),
            ToolGateway(os.path.join(d, "box"), audit_path=os.path.join(d, "audit.jsonl")),
            ScriptedModel(lambda s, u: "guest answer"), memory=self.m, session=session,
        )

    def tearDown(self):
        self.m.close()

    def test_guest_answer_stays_out_of_owner_history(self):  # G14
        from mahiki.context import ChatSession
        session = ChatSession()
        self.core_factory(session=session).handle("tell me a joke", speaker="guest")
        self.assertNotIn("guest answer", session.render())

    def test_rewording_a_held_correction_leaves_one_wording_in_use(self):  # G17
        salary = self.m.write("my fare is 1000 units", "user", "user")
        held = self.m.correct(salary.id, "my bank balance is 2000 units")
        self.assertEqual(held.status, "pending_consent")
        new = self.m.correct(held.id, "my fare is 3000 units")
        self.assertEqual(new.status, "accepted")
        self.assertEqual([x.text for x in self.m.recall("fare")], ["my fare is 3000 units"])
        self.assertNotIn("my fare is 1000 units", [x.text for x in self.m.recall("fare 1000 units")])

    def test_no_in_the_middle_of_a_chain_keeps_the_rest_linked(self):  # G16
        a = self.m.write("my fare is 1000 units", "user", "user")
        b = self.m.correct(a.id, "my fare is 2000 units")
        c = self.m.correct(b.id, "my fare is 3000 units")
        held = self.m.correct(c.id, "my bank balance is 4000 units")
        self.assertEqual(held.status, "pending_consent")
        self.m.consent(held.id, False)
        in_use = [x.text for x in self.m.recall("fare")]
        self.assertEqual(in_use, ["my fare is 3000 units"])
        self.assertEqual(self.m.provenance(c.id).status, "accepted")


class ChainUndoTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_undo_of_a_copy_in_a_corrected_chain_leaves_one_wording(self):  # G18
        a = self.m.write("my fare is 1000 units", "user", "user")
        b = self.m.write("my fare is 1000 units", "user", "user")
        y = self.m.correct(b.id, "my fare is 2000 units")
        self.m.correct(y.id, "my fare is 3000 units")
        self.m.undo(a.id)
        self.assertEqual([x.text for x in self.m.recall("fare")], ["my fare is 3000 units"])


if __name__ == "__main__":
    unittest.main()
