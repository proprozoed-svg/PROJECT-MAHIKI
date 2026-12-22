"""A fact is confirmed only by a second kind of source that says the same thing."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from mahiki.memory import Memory


class Corroboration(unittest.TestCase):
    def setUp(self):
        self.mem = Memory()
        self.addCleanup(self.mem.close)

    def accepted(self):
        return [e.text for e in self.mem.accepted_all()]

    def test_one_kind_of_source_cannot_confirm_itself(self):
        first = self.mem.write("the bank moved to evil.example", "web:a", "web")
        self.mem.write("the bank moved to evil.example", "web:b", "web")
        self.mem.write("the bank moved to evil.example", " WEB :c", "web")
        self.mem.merge_source(first.id, "web:d")
        self.assertEqual(self.accepted(), [])

    def test_two_kinds_of_source_that_agree_do(self):
        self.mem.write("Water boils at 100 C", "web:a", "web")
        self.mem.write("water  boils at 100 c", "specialist:study", "study")
        self.assertEqual(len(self.accepted()), 2)

    def test_unrelated_hindi_facts_do_not_confirm_each_other(self):
        self.mem.write("दवा सुबह लेनी है", "web:a", "web")
        self.mem.write("बैंक बंद हो गया", "specialist:study", "study")
        self.assertEqual(self.accepted(), [])

    def test_a_changed_number_or_sign_is_another_fact(self):
        self.mem.write("take 1.5 mg", "web:a", "web")
        self.mem.write("take 1-5 mg", "specialist:study", "study")
        self.mem.write("!!!", "web:a", "web")
        self.mem.write("!!!", "specialist:study", "study")
        self.assertEqual(self.accepted(), [])

    def test_other_labels_do_not_count_and_yours_cannot_be_used(self):
        self.mem.write("the shop is closed", "http://a.example", "web")
        fact = self.mem.write("the shop is closed", "https://a.example", "web")
        self.mem.write("take 10² mg", "web:a", "web")
        self.mem.write("take 102 mg", "specialist:study", "study")
        self.assertEqual(self.accepted(), [])
        for label in ("user", " Core:x"):
            with self.assertRaises(ValueError):
                self.mem.write("the shop is closed", label, "web")
            with self.assertRaises(ValueError):
                self.mem.merge_source(fact.id, label)

    def test_a_copy_of_your_own_fact_is_not_yours(self):
        mine = self.mem.write("my door code changed", "chat", "user")
        self.mem.merge_source(mine.id, "web:a")
        self.assertEqual([(e.author, e.status) for e in self.mem.candidates()], [("merged", "candidate")])

    def test_hindi_facts_are_found_again_also_in_an_old_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "memory.db")
            old = Memory(path)
            old.write("मेरी बहन का नाम आशा है", "chat", "user")
            old.close()
            conn = sqlite3.connect(path)
            conn.execute("UPDATE memory SET norm = ''")  # what an older build stored
            conn.commit()
            conn.close()
            mem = Memory(path)
            self.addCleanup(mem.close)
            self.assertEqual(len(mem.recall("बहन का नाम")), 1)
            self.assertEqual(mem.recall("बैंक खाता"), [])


if __name__ == "__main__":
    unittest.main()
