"""Correcting memory: 'this is wrong' marks a fact as contradicted, a correction keeps the old wording,
and undo steps back through the journal. Nothing is hard-overwritten. Synthetic facts only."""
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

    def test_correction_replaces_recall_and_keeps_old_wording_in_history(self):
        e = self.m.write("My exam is on March 3", "user", "user")
        before = time.time()
        fixed = self.m.correct(e.id, "My exam is on March 5")
        self.assertEqual(fixed.text, "My exam is on March 5")
        self.assertEqual([x.text for x in self.m.recall("exam march")], ["My exam is on March 5"])
        hist = self.m.history(e.id)
        self.assertEqual(len(hist), 1)
        self.assertEqual((hist[0]["action"], hist[0]["old_text"], hist[0]["undone"]),
                         ("correct", "My exam is on March 3", False))
        self.assertGreaterEqual(hist[0]["changed_at"], before)

    def test_old_wording_is_never_recalled_after_correction(self):
        e = self.m.write("Galaxy J6 has 4 GB RAM", "user", "user")
        self.m.correct(e.id, "Galaxy J6 has 3 GB RAM")
        hits = [x.text for x in self.m.recall("galaxy J6 RAM")]
        self.assertEqual(hits, ["Galaxy J6 has 3 GB RAM"])
        self.assertFalse(any("4 GB" in t for t in hits))

    def test_undo_restores_the_old_wording(self):
        e = self.m.write("Chemistry notes are in English", "user", "user")
        self.m.correct(e.id, "Chemistry notes are in Hindi")
        restored = self.m.undo(e.id)
        self.assertEqual(restored.text, "Chemistry notes are in English")
        self.assertEqual([x.text for x in self.m.recall("chemistry notes")], ["Chemistry notes are in English"])
        self.assertTrue(self.m.history(e.id)[0]["undone"])

    def test_undo_steps_back_through_several_changes(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        self.m.correct(e.id, "Exam is on March 5")
        self.m.correct(e.id, "Exam is on March 7")
        self.assertEqual(self.m.undo(e.id).text, "Exam is on March 5")
        self.assertEqual(self.m.undo(e.id).text, "Exam is on March 3")
        with self.assertRaises(LookupError):
            self.m.undo(e.id)

    def test_contradicted_fact_is_not_recalled_but_is_kept(self):
        e = self.m.write("The user's bank PIN is 1234", "user", "user")
        marked = self.m.contradict(e.id, "this is not true")
        self.assertEqual(marked.status, STATUS_CONTRADICTED)
        self.assertEqual(self.m.recall("bank PIN"), [])
        self.assertEqual([x.id for x in self.m.contradicted()], [e.id])
        self.assertEqual(self.m.history(e.id)[0]["note"], "this is not true")
        self.assertIn("marked wrong", marked.why().lower())

    def test_undo_brings_back_a_contradicted_fact(self):
        e = self.m.write("Mahiki is the companion", "user", "user")
        self.m.contradict(e.id)
        self.assertEqual(self.m.recall("companion mahiki"), [])
        restored = self.m.undo(e.id)
        self.assertEqual(restored.status, "accepted")
        self.assertEqual(len(self.m.recall("companion mahiki")), 1)

    def test_contradicting_twice_adds_one_history_row(self):
        e = self.m.write("Fact to check", "user", "user")
        self.m.contradict(e.id)
        self.m.contradict(e.id)
        self.assertEqual(len(self.m.history(e.id)), 1)

    def test_untrusted_correction_stays_a_candidate_until_confirmed(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        fixed = self.m.correct(e.id, "Exam is on April 1", source="web:site-a", author="web")
        self.assertEqual(fixed.status, "candidate")
        self.assertEqual(self.m.recall("exam"), [])
        self.m.accept(e.id)
        self.assertEqual([x.text for x in self.m.recall("exam")], ["Exam is on April 1"])

    def test_forget_removes_the_journal_too(self):
        e = self.m.write("Old fact about the user", "user", "user")
        self.m.correct(e.id, "New fact about the user")
        self.assertTrue(self.m.forget(e.id))
        self.assertEqual(self.m.history(e.id), [])
        self.assertEqual(self.m.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0], 0)

    def test_bad_input_is_refused(self):
        e = self.m.write("Exam is on March 3", "user", "user")
        with self.assertRaises(ValueError):
            self.m.correct(e.id, "   ")
        with self.assertRaises(ValueError):
            self.m.correct(e.id, "  EXAM is on   march 3 ")  # only case and spacing differ, nothing to correct
        with self.assertRaises(KeyError):
            self.m.correct(999, "anything")
        with self.assertRaises(KeyError):
            self.m.contradict(999)
        with self.assertRaises(KeyError):
            self.m.undo(999)
        with self.assertRaises(LookupError):
            self.m.undo(e.id)  # nothing changed yet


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
            m.correct(1, "New fact kept")
            self.assertEqual(m.undo(1).text, "Old fact kept")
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
        self.core.handle("when is my exam in march")
        self.assertIn("my exam is on March 5", self.seen[-1])
        self.assertNotIn("March 3", self.seen[-1])

    def test_that_is_wrong_hides_the_fact_and_undo_brings_it_back(self):
        self.core.handle("remember my bank PIN is 1234")
        self.assertEqual(self.core.handle("that is wrong #1 not my real PIN").state, "done")
        self.core.handle("what is my bank PIN")
        self.assertNotIn("1234", self.seen[-1])
        self.assertEqual(self.core.handle("undo #1").state, "done")
        self.core.handle("what is my bank PIN")
        self.assertIn("1234", self.seen[-1])

    def test_bad_references_are_rejected_politely(self):
        self.assertEqual(self.core.handle("undo #42").state, "rejected")
        self.assertEqual(self.core.handle("correct #42 to something").state, "rejected")
        self.core.handle("remember my exam is on March 3")
        self.assertEqual(self.core.handle("undo #1").state, "rejected")  # nothing to undo yet

    def test_ordinary_messages_are_not_treated_as_corrections(self):
        self.core.handle("remember my exam is on March 3")
        self.core.handle("can you undo the cooking mess")
        self.assertEqual(self.memory.count(), 1)
        self.assertEqual(self.memory.history(1), [])


if __name__ == "__main__":
    unittest.main()
