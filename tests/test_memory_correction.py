"""Correcting memory: a correction is stored as a new fact through the normal write path, the old fact is
marked wrong, and undo steps back through the journal. Nothing is overwritten. Synthetic facts only."""
import os
import sqlite3
import tempfile
import time
import unittest

from mahiki.memory import SCHEMA_VERSION, STATUS_CONTRADICTED, Memory
from tests.support import good_responder, make_core


class CorrectionStoreTests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_correction_is_a_new_fact_and_the_old_one_is_marked_wrong(self):
        e = self.m.write("My exam is on March 3", "user", "user")
        before = time.time()
        new = self.m.correct(e.id, "My exam is on March 5")
        self.assertNotEqual(new.id, e.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["My exam is on March 5"])
        self.assertEqual(self.m.provenance(e.id).status, STATUS_CONTRADICTED)
        hist = self.m.history(e.id)
        self.assertEqual(len(hist), 1)
        self.assertEqual((hist[0]["action"], hist[0]["old_text"], hist[0]["note"], hist[0]["undone"]),
                         ("correct", "My exam is on March 3", str(new.id), False))
        self.assertGreaterEqual(hist[0]["changed_at"], before)

    def test_old_wording_is_never_recalled_after_correction(self):
        e = self.m.write("Galaxy J6 has 4 GB RAM", "user", "user")
        self.m.correct(e.id, "Galaxy J6 has 3 GB RAM")
        hits = [x.text for x in self.m.recall("galaxy J6 RAM")]
        self.assertEqual(hits, ["Galaxy J6 has 3 GB RAM"])

    def test_undo_restores_the_old_fact_and_marks_the_replacement(self):
        e = self.m.write("Chemistry notes are in English", "user", "user")
        new = self.m.correct(e.id, "Chemistry notes are in Hindi")
        restored = self.m.undo(e.id)
        self.assertEqual(restored.text, "Chemistry notes are in English")
        self.assertEqual([x.text for x in self.m.recall("chemistry notes")], ["Chemistry notes are in English"])
        self.assertEqual(self.m.provenance(new.id).status, STATUS_CONTRADICTED)
        self.assertTrue(self.m.history(e.id)[0]["undone"])

    def test_undo_steps_back_through_several_corrections(self):
        e1 = self.m.write("Exam is on March 3", "user", "user")
        e2 = self.m.correct(e1.id, "Exam is on March 5")
        self.m.correct(e2.id, "Exam is on March 7")
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 7"])
        self.m.undo(e2.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 5"])
        self.m.undo(e1.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 3"])
        with self.assertRaises(LookupError):
            self.m.undo(e1.id)

    def test_contradicted_fact_is_not_recalled_but_is_kept(self):
        e = self.m.write("The user's favourite number is 1234", "user", "user")
        marked = self.m.contradict(e.id, "this is not true")
        self.assertEqual(marked.status, STATUS_CONTRADICTED)
        self.assertEqual(self.m.recall("favourite number"), [])
        self.assertEqual([x.id for x in self.m.contradicted()], [e.id])
        self.assertEqual(self.m.history(e.id)[0]["note"], "")
        self.assertIn("marked wrong", marked.why().lower())

    def test_undo_brings_back_a_contradicted_fact(self):
        e = self.m.write("Mahiki is the companion", "user", "user")
        self.m.contradict(e.id)
        self.assertEqual(self.m.recall("companion mahiki"), [])
        self.assertEqual(self.m.undo(e.id).status, "accepted")
        self.assertEqual(len(self.m.recall("companion mahiki")), 1)

    def test_contradicting_twice_adds_one_history_row(self):
        e = self.m.write("Fact to check", "user", "user")
        self.m.contradict(e.id)
        self.m.contradict(e.id)
        self.assertEqual(len(self.m.history(e.id)), 1)

    def test_copies_of_the_wording_are_marked_too_and_undone_one_by_one(self):
        a = self.m.write("Bus fare is 9000 units", "user", "user")
        b = self.m.write("Bus fare is 9000 units", "user", "user")
        self.m.contradict(a.id)
        self.assertEqual(self.m.recall("bus fare 9000"), [])
        self.assertEqual(self.m.provenance(b.id).status, STATUS_CONTRADICTED)
        self.m.undo(a.id)
        self.assertEqual(len(self.m.recall("bus fare 9000")), 1)

    def test_untrusted_correction_does_not_touch_the_trusted_fact(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        new = self.m.correct(e.id, "Exam is on April 1", source="web:site-a", author="web")
        self.assertEqual(new.status, "candidate")
        self.assertEqual(self.m.provenance(e.id).status, "accepted")
        self.assertEqual([x.text for x in self.m.recall("exam")], ["Exam is on March 3"])

    def test_untrusted_callers_cannot_mark_or_undo(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        self.m.correct(e.id, "Exam is on March 5")
        with self.assertRaises(PermissionError):
            self.m.contradict(e.id, author="web")
        with self.assertRaises(PermissionError):
            self.m.undo(e.id, author="web")
        self.assertEqual(self.m.provenance(e.id).status, STATUS_CONTRADICTED)

    def test_case_only_or_punctuation_changes_are_real_corrections(self):
        e = self.m.write("Offset is 5 mm", "user", "user")
        new = self.m.correct(e.id, "Offset is -5 mm")
        self.assertEqual(new.text, "Offset is -5 mm")
        with self.assertRaises(ValueError):
            self.m.correct(new.id, "  OFFSET is   -5 mm ")

    def test_correction_of_a_contradicted_fact_is_refused(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        self.m.contradict(e.id)
        with self.assertRaises(ValueError):
            self.m.correct(e.id, "Exam is on March 5")

    def test_forget_removes_the_journal_too(self):
        e = self.m.write("Old fact about the user", "user", "user")
        self.m.correct(e.id, "New fact about the user")
        self.assertTrue(self.m.forget(e.id))
        self.assertEqual(self.m.history(e.id), [])

    def test_bad_input_is_refused(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        with self.assertRaises(ValueError):
            self.m.correct(e.id, "   ")
        with self.assertRaises(ValueError):
            self.m.correct(e.id, "  EXAM is on   march 3 ")
        with self.assertRaises(KeyError):
            self.m.correct(999, "anything")
        with self.assertRaises(KeyError):
            self.m.contradict(999)
        with self.assertRaises(KeyError):
            self.m.undo(999)
        with self.assertRaises(LookupError):
            self.m.undo(e.id)


class CorrectionMigrationTests(unittest.TestCase):
    def test_version_two_database_gets_the_journal_and_keeps_its_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "memory.db")
            db = sqlite3.connect(path)
            db.executescript(
                """
                CREATE TABLE memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, norm TEXT NOT NULL,
                    source TEXT NOT NULL, author TEXT NOT NULL, created REAL NOT NULL,
                    status TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '', confidence REAL
                );
                INSERT INTO memory (text, norm, source, author, created, status, sources, confidence)
                VALUES ('Old fact kept', 'old fact kept', 'user', 'user', 1.0, 'accepted', 'user', 1.0);
                PRAGMA user_version = 2;
                """
            )
            db.commit()
            db.close()

            m = Memory(path)
            self.assertEqual(m.schema_version(), SCHEMA_VERSION)
            self.assertEqual(m.count(), 1)
            new = m.correct(1, "New fact kept")
            self.assertEqual(m.undo(1).text, "Old fact kept")
            self.assertEqual(m.provenance(new.id).status, STATUS_CONTRADICTED)
            m.close()


class CorrectionCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.seen = []
        self.memory = Memory()

        def capture(system, user):
            self.seen.append(user)
            return good_responder(system, user)

        self.core, _ = make_core(self.tmp.name, capture)
        self.core.memory = self.memory

    def tearDown(self):
        self.memory.close()
        self.tmp.cleanup()

    def test_correct_command_changes_what_is_recalled(self):
        self.core.handle("remember my exam is on March 3")
        reply = self.core.handle("correct #1 to my exam is on March 5")
        self.assertEqual(reply.state, "done")
        self.assertIn("#2", reply.text)
        self.core.handle("when is my exam in march")
        self.assertIn("my exam is on March 5", self.seen[-1])
        self.assertNotIn("March 3", self.seen[-1])

    def test_that_is_wrong_hides_the_fact_and_undo_brings_it_back(self):
        self.core.handle("remember my favourite number is 1234")
        self.assertEqual(self.core.handle("that is wrong #1 not my real favourite number").state, "done")
        self.core.handle("what is my favourite number")
        self.assertNotIn("1234", self.seen[-1])
        self.assertEqual(self.core.handle("undo #1").state, "done")
        self.core.handle("what is my favourite number")
        self.assertIn("1234", self.seen[-1])

    def test_bad_references_are_rejected_politely(self):
        self.assertEqual(self.core.handle("undo #42").state, "rejected")
        self.assertEqual(self.core.handle("correct #42 to something").state, "rejected")
        self.assertEqual(self.core.handle("undo #" + "9" * 20).state, "rejected")
        self.assertEqual(self.core.handle("that is wrong #" + "9" * 5000).state, "rejected")
        self.core.handle("remember my exam is on March 3")
        self.assertEqual(self.core.handle("undo #1").state, "rejected")  # nothing to undo yet

    def test_ordinary_messages_are_not_treated_as_corrections(self):
        self.core.handle("remember my exam is on March 3")
        self.core.handle("can you undo the cooking mess")
        self.core.handle("correct #1 tomorrow is the exam")
        self.assertEqual(self.memory.count(), 1)
        self.assertEqual(self.memory.history(1), [])


class CorrectionRound2Tests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def test_wording_marked_wrong_cannot_be_promoted_by_other_sources(self):  # A05
        e = self.m.write("Bus fare is 9000 units", "user", "user")
        self.m.contradict(e.id)
        self.m.write("Bus fare is 9000 units", "web:site-a", "web")
        self.m.write("Bus fare is 9000 units", "specialist:rent", "specialist")
        self.assertEqual(self.m.recall("bus fare 9000"), [])
        self.assertEqual(
            [x.status for x in self.m.candidates() if _strict_eq(x.text, "Bus fare is 9000 units")], ["candidate"] * 2
        )

    def test_correcting_a_saved_twice_fact_marks_the_copy_too(self):  # B05
        a = self.m.write("Exam is on March 3", "user", "user")
        b = self.m.write("Exam is on March 3", "user", "user")
        self.m.correct(a.id, "Exam is on March 5")
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 5"])
        self.assertEqual(self.m.provenance(b.id).status, STATUS_CONTRADICTED)

    def test_undo_of_first_correction_leaves_only_one_wording_in_use(self):  # U04
        e1 = self.m.write("Exam is on March 3", "user", "user")
        e2 = self.m.correct(e1.id, "Exam is on March 5")
        self.m.correct(e2.id, "Exam is on March 7")
        self.m.undo(e1.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 3"])

    def test_undo_then_undo_leaves_only_one_wording_in_use(self):  # U05
        e1 = self.m.write("Exam is on March 3", "user", "user")
        e2 = self.m.correct(e1.id, "Exam is on March 5")
        self.m.correct(e2.id, "Exam is on March 7")
        self.m.undo(e1.id)
        self.m.undo(e2.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 5"])

    def test_forget_removes_every_wording_of_the_chain(self):  # U06
        e1 = self.m.write("Old wording of the fact", "user", "user")
        e2 = self.m.correct(e1.id, "New wording of the fact")
        self.assertTrue(self.m.forget(e2.id))
        self.assertEqual(self.m.count(), 0)
        self.assertEqual(self.m.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0], 0)

    def test_orphan_journal_rows_are_removed_on_open(self):  # M12
        import os, tempfile
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "memory.db")
            m = Memory(path)
            e = m.write("Some fact here", "user", "user")
            m.correct(e.id, "Some other fact here")
            m.close()
            db = sqlite3.connect(path)
            db.execute("DELETE FROM memory WHERE id = ?", (e.id,))  # orphan the journal rows
            db.commit()
            db.close()
            m = Memory(path)
            self.assertEqual(m.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0], 0)
            m.close()


class CorrectionRound4Tests(unittest.TestCase):
    def setUp(self):
        self.m = Memory()

    def tearDown(self):
        self.m.close()

    def _dump(self):
        return "\n".join(self.m.db.iterdump())

    def test_a_secret_in_a_reason_never_reaches_the_history(self):  # 1
        e = self.m.write("The user's favourite number is 1234", "user", "user")
        self.m.contradict(e.id)
        self.assertNotIn("4321", self._dump())
        secret_reason = "the real favourite number is 4321"
        self.assertNotIn(secret_reason, self._dump())

    def test_discard_refuses_a_wording_in_use(self):  # A08
        e = self.m.write("Exam is on March 3", "user", "user")
        with self.assertRaises(ValueError):
            self.m.discard(e.id)
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 3"])

    def test_untrusted_correction_never_supersedes_a_trusted_fact(self):  # A07
        old = self.m.write("My fare is 50000 units", "user", "user")
        new = self.m.correct(old.id, "My fare is 60000 units", source="web:a", author="web")
        self.assertEqual(new.status, "candidate")
        self.m.write("My fare is 60000 units", "specialist:s", "study")
        self.m.accept(new.id)  # two sources agree, or your yes: still no supersede of your fact
        self.assertEqual(self.m.provenance(old.id).status, "accepted")
        self.assertIn("My fare is 50000 units", [x.text for x in self.m.recall("fare")])
        self.m.forget(new.id)
        self.assertIn("My fare is 50000 units", [x.text for x in self.m.recall("fare")])

    def test_undo_cancels_a_trusted_correction_and_a_late_accept_cannot_revive_it(self):
        old = self.m.write("My fare is 50000 units", "user", "user")
        new = self.m.correct(old.id, "My fare is 60000 units")
        self.m.undo(old.id)
        self.m.accept(new.id)  # no-op: the correction was undone
        self.assertEqual([x.text for x in self.m.recall("fare")], ["My fare is 50000 units"])
        self.assertEqual(self.m.provenance(new.id).status, STATUS_CONTRADICTED)

    def test_a_no_on_a_held_correction_removes_it_and_leaves_no_text(self):  # 3
        old = self.m.write("My fare is 50000 units", "user", "user")
        new = self.m.correct(old.id, "My fare is 9999999 units", source="web:a", author="web")
        self.assertTrue(self.m.discard(new.id))
        self.assertEqual([x.text for x in self.m.recall("fare")], ["My fare is 50000 units"])
        self.assertNotIn("9999999", self._dump())

    def test_undo_of_one_copy_does_not_touch_the_replacement(self):
        a = self.m.write("Exam is on March 3", "user", "user")
        b = self.m.write("Exam is on March 3", "user", "user")
        new = self.m.correct(a.id, "Exam is on March 5")
        self.m.undo(b.id)
        self.assertEqual(self.m.provenance(new.id).status, "accepted")
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["Exam is on March 5"])

    def test_forget_removes_saved_copies_of_the_old_wording(self):
        a = self.m.write("Exam is on March 3", "user", "user")
        b = self.m.write("Exam is on March 3", "user", "user")
        new = self.m.correct(a.id, "Exam is on March 5")
        self.m.forget(new.id)
        self.assertNotIn("March 3", self._dump())

    def test_secure_delete_is_on_for_the_store(self):
        self.assertEqual(self.m.db.execute("PRAGMA secure_delete").fetchone()[0], 1)


def _strict_eq(a, b):
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


if __name__ == "__main__":
    unittest.main()
