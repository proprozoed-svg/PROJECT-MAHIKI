"""Regression (db attack-audit): the credit ledger must catch a deleted newest row and an edit with the chain
rebuilt, and must refuse writes into a ledger that does not match its signed head."""
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.credit import CreditError, Credit, HEAD_FILE, GENESIS
from mahiki.payments import FakeGateway


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        self.t += 1
        return self.t


class LedgerTamperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name) / "alice"
        self.credit = Credit(self.folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF")
        for n in range(4):
            self.credit.topup(10000 + n, f"top-up {n}")
        self.assertTrue(self.credit.audit()["ok"], "precondition: a clean ledger passes")
        self.db = self.folder / "credit.db"

    def tearDown(self):
        self._tmp.cleanup()

    def _fresh(self):
        return Credit(self.folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF")

    def test_delete_newest_row_is_caught(self):
        con = sqlite3.connect(self.db)
        con.execute("DELETE FROM ledger WHERE seq = (SELECT MAX(seq) FROM ledger)")
        con.commit()
        con.close()
        result = self._fresh().audit()
        self.assertFalse(result["ok"], "a deleted newest row passed the audit")
        self.assertTrue(any("signed head" in p for p in result["problems"]), result["problems"])

    def test_delete_newest_row_freezes_spending_and_refuses_writes(self):
        con = sqlite3.connect(self.db)
        con.execute("DELETE FROM ledger WHERE seq = (SELECT MAX(seq) FROM ledger)")
        con.commit()
        con.close()
        credit = self._fresh()
        credit.audit()
        with self.assertRaises(CreditError):
            credit.topup(500, "after the tamper")

    def test_edit_amount_and_rebuild_chain_is_caught(self):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute("SELECT * FROM ledger ORDER BY seq")]
        rows[1]["amount"] = rows[1]["amount"] * 100  # the attacker inflates one top-up
        prev = GENESIS
        con.execute("DELETE FROM ledger")
        from mahiki.credit import _digest
        for r in rows:  # and rebuilds every digest, as anyone with the database file can
            r["prev"] = prev
            r["digest"] = _digest(prev, r["seq"], r["ts"], r["kind"], r["amount"], r["ref"], r["note"])
            con.execute("INSERT INTO ledger (seq, ts, kind, amount, ref, note, prev, digest) VALUES (?,?,?,?,?,?,?,?)",
                        (r["seq"], r["ts"], r["kind"], r["amount"], r["ref"], r["note"], r["prev"], r["digest"]))
            prev = r["digest"]
        con.commit()
        con.close()
        result = self._fresh().audit()
        self.assertFalse(result["ok"], "an edited and rebuilt ledger passed the audit")
        self.assertTrue(any("signed head" in p for p in result["problems"]), result["problems"])

    def test_forged_head_without_the_key_is_refused(self):
        head = json.loads((self.folder / HEAD_FILE).read_text())
        head["mac"] = "0" * 64  # someone tries to sign a head without the key
        (self.folder / HEAD_FILE).write_text(json.dumps(head))
        self.assertFalse(self._fresh().audit()["ok"], "a forged head passed the audit")

    def test_missing_head_with_entries_is_refused(self):
        (self.folder / HEAD_FILE).unlink()
        result = self._fresh().audit()
        self.assertFalse(result["ok"])
        self.assertTrue(any("no signed head" in p for p in result["problems"]), result["problems"])

    def test_writes_go_on_after_a_clean_crash_before_the_head(self):
        """A crash after a commit and before its head was written: the head is re-signed, the ledger is not refused."""
        head = json.loads((self.folder / HEAD_FILE).read_text())
        # Pretend the head write was lost: rewind it to the row before the newest.
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        prev_row = con.execute("SELECT seq, digest FROM ledger ORDER BY seq DESC LIMIT 1 OFFSET 1").fetchone()
        con.close()
        from mahiki.credit import _head_mac
        from mahiki.serverkey import load_key
        key = load_key("credit.key", "MAHIKI_CREDIT_KEY")
        lagging = {"seq": prev_row["seq"], "digest": prev_row["digest"],
                   "mac": _head_mac(key, prev_row["seq"], prev_row["digest"])}
        (self.folder / HEAD_FILE).write_text(json.dumps(lagging))
        credit = self._fresh()
        self.assertTrue(credit.audit()["ok"], "a head that only lags one commit was refused")
        credit.topup(1, "a write after the crash")  # a write re-signs the lagging head, then signs its own
        self.assertEqual(json.loads((self.folder / HEAD_FILE).read_text())["seq"], head["seq"] + 1)


class AdoptHeadTests(unittest.TestCase):
    def test_adopt_refused_when_a_head_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "carol"
            credit = Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF")
            credit.topup(500, "x")
            con = sqlite3.connect(folder / "credit.db")
            con.execute("DELETE FROM ledger WHERE seq = (SELECT MAX(seq) FROM ledger)")
            con.commit()
            con.close()
            with self.assertRaises(CreditError):
                Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF").adopt_head()

    def test_adopt_signs_a_ledger_that_has_no_head_yet(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "dan"
            credit = Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF")
            credit.topup(500, "x")
            (folder / HEAD_FILE).unlink()  # a ledger from before heads existed
            self.assertFalse(credit.audit()["ok"], "precondition: a missing head is refused")
            credit.adopt_head()
            self.assertTrue(Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF").audit()["ok"])


class ConcurrentTopupTests(unittest.TestCase):
    def test_threads_topping_up_keep_every_entry_and_the_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "bob"
            credit = Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF")
            errors = []

            def worker(n):
                try:
                    for i in range(10):
                        credit.topup(100, f"t{n}-{i}")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            result = Credit(folder, gateway=FakeGateway(), clock=Clock(), synchronous="OFF").audit()
            self.assertTrue(result["ok"], result["problems"])
            self.assertEqual(result["topups"], 6 * 10 * 100)


if __name__ == "__main__":
    unittest.main()
