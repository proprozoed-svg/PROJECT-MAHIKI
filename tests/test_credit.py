"""Prepaid credit: ledger, caps, holds, refunds, expiry, races, tamper detection, isolation, and the tap rule."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki import credit
from mahiki.credit import Credit, CreditError, FakeRail, Rules, auto_ok, paise_from_rupees, payment_handler, save_rules
from mahiki.gateway import Denied, NeedsApproval, ToolGateway

RULES = Rules(order_cap=8000, daily_cap=50000, auto_approve=500, low_balance=1000)


class Clock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name) / "alice"
        self.clock = Clock()
        self.rail = FakeRail()
        self.credit = Credit(self.folder, rail=self.rail, clock=self.clock)
        save_rules(self.folder, RULES)

    def tearDown(self):
        self._tmp.cleanup()


class AmountTests(unittest.TestCase):
    def test_rupees_become_paise(self):
        self.assertEqual(paise_from_rupees("500"), 50000)
        self.assertEqual(paise_from_rupees("12.5"), 1250)
        self.assertEqual(paise_from_rupees("0.01"), 1)

    def test_bad_amounts_are_refused(self):
        for text in ["0", "-5", "1.234", "abc", "", "1e3", "NaN", "Infinity", "+5", " "]:
            with self.subTest(text=text):
                with self.assertRaises(CreditError):
                    paise_from_rupees(text)


class LedgerTests(Base):
    def test_balance_is_the_sum_of_entries(self):
        self.credit.topup(50000, "gift card")
        self.credit.topup(20000, "gift card 2")
        self.assertEqual(self.credit.balance(), 70000)
        self.assertTrue(self.credit.verify()[0])

    def test_topup_rejects_bad_amounts(self):
        for bad in [0, -1, True, 1.5, 10**12]:
            with self.subTest(bad=bad):
                with self.assertRaises(CreditError):
                    self.credit.topup(bad)

    def test_no_rules_means_nothing_can_be_spent(self):
        self.credit.topup(50000)
        (self.folder / credit.RULES_FILE).unlink()
        with self.assertRaises(CreditError):
            self.credit.pay(100, "Shop")

    def test_invalid_rules_file_means_nothing_can_be_spent(self):
        self.credit.topup(50000)
        (self.folder / credit.RULES_FILE).write_text('{"order_cap": "lots"}', encoding="utf-8")
        with self.assertRaises(CreditError):
            self.credit.pay(100, "Shop")


class SpendingTests(Base):
    def test_a_payment_spends_the_hold_and_reduces_the_balance(self):
        self.credit.topup(50000)
        out = self.credit.pay(3000, "Book Shop")
        self.assertEqual(out["status"], "spent")
        self.assertEqual(self.credit.balance(), 47000)
        self.assertEqual(self.rail.charges, [(out["ref"], 3000, "Book Shop")])
        kinds = [e["kind"] for e in self.credit.view(recent=50)["entries"]]
        self.assertEqual(kinds, ["topup", "hold", "spend"])

    def test_over_the_balance_is_refused(self):
        self.credit.topup(1000)
        with self.assertRaises(CreditError):
            self.credit.pay(2000, "Shop")
        self.assertEqual(self.rail.charges, [])

    def test_over_the_order_cap_is_refused(self):
        self.credit.topup(100000)
        with self.assertRaises(CreditError):
            self.credit.pay(RULES.order_cap + 1, "Shop")

    def test_over_the_daily_cap_is_refused_and_resets_next_day(self):
        self.credit.topup(200000)
        for _ in range(6):  # 6 x 8000 = 48000, under the 50000 daily cap
            self.credit.pay(8000, "Shop")
        with self.assertRaises(CreditError):
            self.credit.pay(8000, "Shop")  # 56000 would pass the daily cap
        self.clock.t += 86400 + 60  # next UTC day
        self.credit.pay(8000, "Shop")

    def test_bad_merchant_is_refused(self):
        self.credit.topup(50000)
        for bad in ["", "x" * 41, "<script>", "Shop; rm -rf"]:
            with self.subTest(bad=bad):
                with self.assertRaises(CreditError):
                    self.credit.pay(100, bad)


class RefundAndReleaseTests(Base):
    def test_a_failed_rail_releases_the_hold_and_keeps_the_money(self):
        self.credit.topup(50000)
        self.rail.fail = True
        with self.assertRaises(CreditError):
            self.credit.pay(3000, "Shop")
        self.assertEqual(self.credit.balance(), 50000)
        self.assertEqual(self.rail.charges, [])
        self.assertIn("release", [e["kind"] for e in self.credit.view(recent=50)["entries"]])

    def test_owner_refund_returns_a_spent_payment_once(self):
        self.credit.topup(50000)
        out = self.credit.pay(3000, "Shop")
        self.credit.refund(out["ref"])
        self.assertEqual(self.credit.balance(), 50000)
        with self.assertRaises(CreditError):
            self.credit.refund(out["ref"])  # already refunded

    def test_refund_of_an_open_hold_is_refused(self):
        self.credit.topup(50000)
        ref = self.credit.hold(3000, "Shop")
        with self.assertRaises(CreditError):
            self.credit.refund(ref)


class HoldExpiryTests(Base):
    def test_an_unfinished_hold_expires_and_returns_the_money(self):
        self.credit.topup(50000)
        ref = self.credit.hold(3000, "Shop")
        self.assertEqual(self.credit.balance(), 47000)
        self.clock.t += credit.HOLD_TTL_S + 1
        self.assertEqual(self.credit.balance(), 50000)
        self.assertIn("expire", [e["kind"] for e in self.credit.view(recent=50)["entries"]])
        with self.assertRaises(CreditError):
            self.credit.release(ref)  # already expired

    def test_a_hold_inside_its_window_is_kept(self):
        self.credit.topup(50000)
        self.credit.hold(3000, "Shop")
        self.clock.t += credit.HOLD_TTL_S - 60
        self.assertEqual(self.credit.balance(), 47000)


class RaceTests(Base):
    def test_two_spends_against_one_balance_only_one_passes(self):
        self.credit.topup(10000)
        barrier = threading.Barrier(2)
        results: list[str] = []

        def spend():
            mine = Credit(self.folder, rail=self.rail, clock=self.clock)  # its own connection, like a second process
            barrier.wait()
            try:
                mine.pay(8000, "Shop")
                results.append("ok")
            except CreditError:
                results.append("refused")

        threads = [threading.Thread(target=spend) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ["ok", "refused"])
        self.assertEqual(self.credit.balance(), 2000)
        self.assertEqual(len(self.rail.charges), 1)


class TamperTests(Base):
    def test_an_edited_amount_is_detected(self):
        self.credit.topup(50000)
        self.credit.pay(3000, "Shop")
        conn = sqlite3.connect(self.folder / credit.DB_FILE)
        conn.execute("UPDATE ledger SET amount = 999999 WHERE seq = 1")
        conn.commit()
        conn.close()
        ok, last_good = self.credit.verify()
        self.assertFalse(ok)
        self.assertEqual(last_good, 0)
        self.assertFalse(self.credit.view()["chain_ok"])

    def test_a_deleted_entry_is_detected(self):
        self.credit.topup(50000)
        self.credit.topup(10000)
        self.credit.topup(10000)
        conn = sqlite3.connect(self.folder / credit.DB_FILE)
        conn.execute("DELETE FROM ledger WHERE seq = 2")
        conn.commit()
        conn.close()
        self.assertFalse(self.credit.verify()[0])


class IsolationTests(unittest.TestCase):
    def test_each_user_has_their_own_balance_and_ledger(self):
        with tempfile.TemporaryDirectory() as t:
            a = Credit(Path(t) / "alice")
            b = Credit(Path(t) / "bob")
            a.topup(50000)
            self.assertEqual(a.balance(), 50000)
            self.assertEqual(b.balance(), 0)
            self.assertNotIn("50000", str(b.view()["entries"]))


class TapRuleTests(Base):
    def gateway(self, approver=None):
        return ToolGateway(self.folder / "sandbox", approver=approver,
                           handlers={"payment.intent": payment_handler(self.folder, rail=self.rail, clock=self.clock)},
                           auto_approve=lambda tool, args: auto_ok(self.folder, tool, args))

    def test_small_payment_skips_the_tap(self):
        self.credit.topup(50000)
        asked = []
        gw = self.gateway(approver=lambda *a: asked.append(a) or True)
        out = gw.call("t", "payment.intent", {"amount_paise": 400, "merchant": "Chai"}, frozenset({"payment.intent"}))
        self.assertEqual(asked, [])
        self.assertEqual(out["status"], "spent")

    def test_a_payment_over_the_limit_needs_the_tap(self):
        self.credit.topup(50000)
        asked = []
        gw = self.gateway(approver=lambda *a: asked.append(a) or False)
        with self.assertRaises(NeedsApproval):
            gw.call("t", "payment.intent", {"amount_paise": 600, "merchant": "Shop"},
                    frozenset({"payment.intent"}))
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.rail.charges, [])

    def test_no_approver_means_no_payment(self):
        self.credit.topup(50000)
        gw = self.gateway(approver=None)
        with self.assertRaises(NeedsApproval):
            gw.call("t", "payment.intent", {"amount_paise": 600, "merchant": "Shop"},
                    frozenset({"payment.intent"}))

    def test_auto_approve_never_widens_the_caps(self):
        self.credit.topup(50000)
        save_rules(self.folder, Rules(order_cap=8000, daily_cap=1000, auto_approve=500))
        gw = self.gateway(approver=None)
        args = {"amount_paise": 400, "merchant": "Shop"}
        gw.call("t", "payment.intent", args, frozenset({"payment.intent"}))  # 400: under the daily cap
        gw.call("t", "payment.intent", args, frozenset({"payment.intent"}))  # 800: still under
        with self.assertRaises(CreditError):  # 1200 is over the daily cap; skipping the tap does not change that
            gw.call("t", "payment.intent", args, frozenset({"payment.intent"}))
        self.assertEqual(self.credit.balance(), 49200)

    def test_auto_ok_rules(self):
        self.assertTrue(auto_ok(self.folder, "payment.intent", {"amount_paise": 500}))
        self.assertFalse(auto_ok(self.folder, "payment.intent", {"amount_paise": 501}))
        self.assertFalse(auto_ok(self.folder, "fs.delete", {"amount_paise": 1}))
        self.assertFalse(auto_ok(self.folder, "payment.intent", {"amount_paise": True}))
        self.assertFalse(auto_ok(self.folder, "payment.intent", {"amount_paise": "5"}))

    def test_bad_arguments_are_refused(self):
        self.credit.topup(50000)
        with self.assertRaises(CreditError):
            payment_handler(self.folder, rail=self.rail, clock=self.clock)({"amount_paise": 1, "x": 1})


if __name__ == "__main__":
    unittest.main()
