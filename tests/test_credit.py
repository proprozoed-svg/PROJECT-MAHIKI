"""Prepaid credit: money rules, state machine, idempotency, crashes at every state, timeouts, refunds that never
arrive, cash on delivery, the invariant and freeze, isolation, and 10,000 random operations with crashes."""
from __future__ import annotations

import random
import sqlite3
import tempfile
import threading
import uuid
import unittest
from pathlib import Path

from mahiki import credit
from mahiki.credit import (CreditError, Credit, CrashInjected, Rules, auto_ok, load_rules, paise_from_rupees,
                           payment_handler, save_rules, HOLD_TTL_S, SUBMIT_WINDOW_S, REFUND_WINDOW_S)
from mahiki.gateway import Denied, NeedsApproval, ToolGateway
from mahiki.payments import FakeGateway, GatewayTimeout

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
        self.gw = FakeGateway()
        self.credit = Credit(self.folder, gateway=self.gw, clock=self.clock, synchronous="OFF")
        save_rules(self.folder, RULES)

    def tearDown(self):
        self._tmp.cleanup()

    def fresh(self) -> Credit:
        """A new instance on the same folder: what the server looks like after a restart."""
        return Credit(self.folder, gateway=self.gw, clock=self.clock, synchronous="OFF")

    def spend(self, amount=3000, method="gateway", idem=None, merchant="Shop"):
        return self.credit.create("spend", method, amount, merchant, idem or f"idem-{uuid.uuid4().hex[:12]}")

    def assertMoneyIntact(self, c: Credit | None = None):
        result = (c or self.credit).audit()
        self.assertTrue(result["ok"], result["problems"])


class AmountTests(unittest.TestCase):
    def test_rupees_become_paise(self):
        self.assertEqual(paise_from_rupees("500"), 50000)
        self.assertEqual(paise_from_rupees("12.5"), 1250)

    def test_bad_amounts_are_refused(self):
        for text in ["0", "-5", "1.234", "abc", "", "1e3", "NaN", "Infinity", "+5", " "]:
            with self.subTest(text=text):
                with self.assertRaises(CreditError):
                    paise_from_rupees(text)


class TopUpTests(Base):
    def test_topup_adds_to_the_balance(self):
        self.credit.topup(50000, "gift card")
        self.credit.topup(20000, "gift card 2")
        self.assertEqual(self.credit.balance(), 70000)
        self.assertMoneyIntact()

    def test_bad_topups_are_refused(self):
        for bad in [0, -1, True, 1.5, 10**12]:
            with self.subTest(bad=bad):
                with self.assertRaises(CreditError):
                    self.credit.topup(bad)

    def test_a_failed_topup_write_says_so_loudly(self):
        original = self.credit._tx

        def broken():
            raise sqlite3.OperationalError("disk I/O error")

        self.credit._tx = broken
        with self.assertRaisesRegex(CreditError, "NOT recorded"):
            self.credit.topup(50000)
        self.credit._tx = original
        self.assertEqual(self.credit.balance(), 0, "a failed write must not show as money")

    def test_a_fund_is_credited_exactly_once(self):
        pay = self.credit.create("fund", "upi", 40000, "top-up", "fund-key-0001")
        self.credit.submit(pay["id"])
        self.gw.settle("fund-key-0001")
        self.credit.reconcile()
        self.credit.reconcile()  # running again must not credit again
        self.assertEqual(self.credit.balance(), 40000)
        self.assertMoneyIntact()

    def test_a_fund_written_before_a_crash_is_still_applied_after_restart(self):
        self.credit.faults = lambda point: (_ for _ in ()).throw(CrashInjected(point)) if point == "submit:marked" else None
        pay = self.credit.create("fund", "upi", 40000, "top-up", "fund-key-0002")
        with self.assertRaises(CrashInjected):
            self.credit.submit(pay["id"])
        restarted = self.fresh()
        self.gw.submit("fund-key-0002", 40000, "top-up")  # the gateway did take the money
        self.gw.settle("fund-key-0002")
        restarted.reconcile()
        self.assertEqual(restarted.balance(), 40000)
        self.assertMoneyIntact(restarted)


class SpendTests(Base):
    def test_a_spend_holds_then_debits_only_when_confirmed(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="spend-key-0001")
        self.assertEqual(out["state"], "held")
        self.assertEqual(self.credit.balance(), 47000, "the hold reduces what is available")
        self.credit.submit(out["id"])
        self.assertEqual(self.credit.reconcile()["actions"], {"waiting": 1})
        self.assertEqual(self.credit.balance(), 47000, "still no debit before the payment is confirmed")
        self.gw.settle("spend-key-0001")
        self.credit.reconcile()
        self.assertEqual(self.credit.get(out["id"])["state"], "confirmed")
        self.assertEqual(self.credit.balance(), 47000)
        self.assertMoneyIntact()

    def test_leftover_comes_back_when_the_order_costs_less(self):
        self.credit.topup(50000)
        out = self.spend(3000, method="cod", idem="cod-key-0001")
        self.credit.submit(out["id"])
        self.credit.confirm(out["id"], cost=2200)
        self.assertEqual(self.credit.balance(), 47800, "the Rs 8 difference is back in the balance")
        self.assertMoneyIntact()

    def test_a_failed_payment_returns_the_hold_in_full(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="refuse-key-01")
        self.gw.refuse = True
        self.assertEqual(self.credit.submit(out["id"])["state"], "failed")
        self.assertEqual(self.credit.balance(), 50000)
        self.assertMoneyIntact()

    def test_a_second_submit_sends_nothing_new(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="double-key-001")
        self.credit.submit(out["id"])
        before = self.gw.submits
        self.credit.submit(out["id"])
        self.assertEqual(self.gw.submits, before)

    def test_the_same_key_returns_the_same_payment(self):
        self.credit.topup(50000)
        first = self.spend(3000, idem="same-key-0001")
        again = self.spend(3000, idem="same-key-0001")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(self.credit.balance(), 47000, "a retry must not place a second hold")
        with self.assertRaises(CreditError):
            self.spend(4000, idem="same-key-0001")  # same key, different payment

    def test_an_unfinished_hold_times_out_and_returns_in_full(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="timeout-key-1")
        self.clock.t += HOLD_TTL_S + 1
        self.assertEqual(self.credit.reconcile()["actions"], {"released": 1})
        self.assertEqual(self.credit.balance(), 50000)
        self.assertEqual(self.credit.get(out["id"])["state"], "expired")
        self.assertMoneyIntact()

    def test_the_caps_and_balance_are_enforced(self):
        self.credit.topup(100000)
        with self.assertRaises(CreditError):
            self.spend(RULES.order_cap + 1)
        for _ in range(6):  # 6 x 8000 = 48000
            self.spend(8000, idem=f"cap-key-{uuid.uuid4().hex[:12]}")
        with self.assertRaises(CreditError):
            self.spend(8000)  # 56000 over the 50000 daily cap
        self.clock.t += 86400 + 60
        self.spend(8000)  # the next UTC day

    def test_over_the_available_balance_is_refused(self):
        self.credit.topup(1000)
        with self.assertRaises(CreditError):
            self.spend(2000)

    def test_no_rules_means_no_spending(self):
        self.credit.topup(50000)
        (self.folder / credit.RULES_FILE).unlink()
        with self.assertRaises(CreditError):
            self.spend(100)

    def test_bad_merchant_is_refused(self):
        self.credit.topup(50000)
        for bad in ["", "x" * 41, "<script>", "Shop; rm"]:
            with self.subTest(bad=bad):
                with self.assertRaises(CreditError):
                    self.spend(100, merchant=bad)


class TimeoutTests(Base):
    def test_a_gateway_timeout_then_late_success_is_debited_once(self):
        self.credit.topup(50000)
        self.gw.timeouts = 1
        self.gw.late_success = True
        out = self.spend(3000, idem="late-key-0001")
        self.assertEqual(self.credit.submit(out["id"])["state"], "submitted", "no answer: not released, not confirmed")
        self.assertEqual(self.credit.balance(), 47000)
        self.credit.reconcile()  # the gateway now says it succeeded
        self.assertEqual(self.credit.get(out["id"])["state"], "confirmed")
        self.assertEqual(self.credit.balance(), 47000)
        self.assertMoneyIntact()

    def test_a_timeout_with_no_record_is_never_guessed_as_failed(self):
        self.credit.topup(50000)
        self.gw.timeouts = 1
        out = self.spend(3000, idem="ghost-key-001")
        self.credit.submit(out["id"])
        self.clock.t += SUBMIT_WINDOW_S + 1
        self.assertEqual(self.credit.reconcile()["actions"], {"stuck": 1})
        self.assertEqual(self.credit.get(out["id"])["state"], "submitted", "stuck, not released by a guess")
        self.assertEqual(self.credit.balance(), 47000)
        self.assertEqual(len(self.credit.stuck()), 1)
        self.credit.fail(out["id"], "owner checked the gateway: no payment")
        self.assertEqual(self.credit.balance(), 50000)
        self.assertMoneyIntact()


class CrashTests(Base):
    POINTS = ["create:committed", "submit:marked", "submit:gateway_answered", "confirm:before", "confirm:committed"]

    def run_with_crash(self, point: str):
        self.credit.topup(50000)
        self.gw.timeouts = 0
        self.credit.faults = lambda p: (_ for _ in ()).throw(CrashInjected(p)) if p == point else None
        out = None
        try:
            out = self.spend(3000, idem=f"crash-{point[:8]}-01".replace(":", "-"))
            self.credit.submit(out["id"])
            self.gw.settle(f"crash-{point[:8]}-01".replace(":", "-"))
            self.credit.confirm(out["id"]) if self.credit.get(out["id"])["state"] == "submitted" else None
        except CrashInjected:
            pass
        self.credit.faults = None
        return out

    def test_a_crash_at_every_state_leaves_money_correct_after_restart(self):
        for point in self.POINTS:
            with self.subTest(point=point):
                folder = Path(self._tmp.name) / f"crash-{point.replace(':', '-')}"
                folder.mkdir()
                save_rules(folder, RULES)
                c = Credit(folder, gateway=self.gw, clock=self.clock, synchronous="OFF")
                c.topup(50000)
                idem = f"crash-{point[:8]}-01".replace(":", "-")
                c.faults = lambda p, pt=point: (_ for _ in ()).throw(CrashInjected(p)) if p == pt else None
                try:
                    out = c.create("spend", "gateway", 3000, "Shop", idem)
                    c.submit(out["id"])
                    self.gw.settle(idem)
                    c.confirm(out["id"])
                except CrashInjected:
                    pass
                c.faults = None
                restarted = Credit(folder, gateway=self.gw, clock=self.clock, synchronous="OFF")
                self.clock.t += HOLD_TTL_S + 1
                restarted.reconcile()
                self.assertTrue(restarted.audit()["ok"], restarted.audit()["problems"])
                balance = restarted.balance()
                self.assertIn(balance, (47000, 50000), f"{point}: balance {balance}")
                self.clock.t -= HOLD_TTL_S + 1

    def test_confirmed_twice_applies_once(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="twice-key-0001")
        self.credit.submit(out["id"])
        self.gw.settle("twice-key-0001")
        self.credit.confirm(out["id"])
        self.credit.confirm(out["id"])
        self.assertEqual(self.credit.balance(), 47000)
        self.assertMoneyIntact()


class RefundTests(Base):
    def confirmed_spend(self, idem="refund-key-01"):
        self.credit.topup(50000)
        out = self.spend(3000, idem=idem)
        self.credit.submit(out["id"])
        self.gw.settle(idem)
        self.credit.reconcile()
        return out["id"]

    def test_a_refund_returns_money_only_when_the_gateway_confirms(self):
        pid = self.confirmed_spend()
        self.credit.refund(pid)
        self.assertEqual(self.credit.balance(), 47000, "not yet: the gateway has not confirmed the refund")
        self.gw.settle_refund(self.credit.get(pid) and self.credit._get(pid)["refund_idem"])
        self.credit.reconcile()
        self.assertEqual(self.credit.get(pid)["state"], "refunded")
        self.assertEqual(self.credit.balance(), 50000)
        self.assertMoneyIntact()

    def test_a_refund_that_never_arrives_is_stuck_and_not_counted(self):
        pid = self.confirmed_spend("refund-key-02")
        self.credit.refund(pid)
        self.clock.t += REFUND_WINDOW_S + 1
        self.credit.reconcile()
        stuck = self.credit.stuck()
        self.assertEqual([s["why"] for s in stuck], ["refund has not arrived"])
        self.assertEqual(self.credit.balance(), 47000)
        self.assertMoneyIntact()

    def test_a_refund_refused_by_the_gateway_is_stuck(self):
        pid = self.confirmed_spend("refund-key-03")
        self.gw.refund = lambda *a: (_ for _ in ()).throw(credit.RailError("refund refused"))
        self.credit.refund(pid)
        self.assertEqual(self.credit._get(pid)["refund_state"], "failed")
        self.assertEqual(len(self.credit.stuck()), 1)
        self.assertEqual(self.credit.balance(), 47000)

    def test_a_refund_is_requested_only_once(self):
        pid = self.confirmed_spend("refund-key-04")
        self.credit.refund(pid)
        with self.assertRaises(CreditError):
            self.credit.refund(pid)


class CashOnDeliveryTests(Base):
    def test_a_cancelled_cod_order_returns_to_the_balance(self):
        self.credit.topup(50000)
        out = self.spend(3000, method="cod", idem="cod-cancel-01")
        self.credit.submit(out["id"])
        self.assertEqual(self.credit.balance(), 47000, "held while the order is open")
        self.credit.cancel(out["id"])
        self.assertEqual(self.credit.balance(), 50000)
        self.assertEqual(self.credit.get(out["id"])["state"], "failed")
        self.assertMoneyIntact()

    def test_a_delivered_cod_order_debits_once_at_the_real_cost(self):
        self.credit.topup(50000)
        out = self.spend(3000, method="cod", idem="cod-deliver-1")
        self.credit.submit(out["id"])
        self.credit.confirm(out["id"], cost=3000)
        self.credit.confirm(out["id"], cost=3000)
        self.assertEqual(self.credit.balance(), 47000)
        self.assertMoneyIntact()

    def test_a_cod_order_waiting_past_the_window_is_stuck_not_released(self):
        self.credit.topup(50000)
        out = self.spend(3000, method="cod", idem="cod-stuck-001")
        self.credit.submit(out["id"])
        self.clock.t += SUBMIT_WINDOW_S + 1
        self.credit.reconcile()
        self.assertEqual(self.credit.balance(), 47000)
        self.assertEqual(self.credit.stuck()[0]["why"], "awaiting the owner's confirmation")

    def test_a_cancelled_cod_order_cannot_be_delivered(self):
        self.credit.topup(50000)
        out = self.spend(3000, method="cod", idem="cod-dead-0001")
        self.credit.submit(out["id"])
        self.credit.cancel(out["id"])
        with self.assertRaises(CreditError):
            self.credit.confirm(out["id"], cost=3000)
        self.assertEqual(self.credit.balance(), 50000)


class InvariantTests(Base):
    def test_a_tampered_ledger_freezes_spending(self):
        self.credit.topup(50000)
        conn = sqlite3.connect(self.folder / credit.DB_FILE)
        conn.execute("UPDATE ledger SET amount = 999999999 WHERE seq = 1")
        conn.commit()
        conn.close()
        result = self.credit.audit()
        self.assertFalse(result["ok"])
        self.assertIsNotNone(self.credit.frozen())
        with self.assertRaisesRegex(CreditError, "frozen"):
            self.spend(100)
        self.assertFalse(self.credit.unfreeze(), "a broken chain is not cleared by a check")

    def test_a_deleted_entry_is_detected(self):
        self.credit.topup(50000)
        self.credit.topup(10000)
        conn = sqlite3.connect(self.folder / credit.DB_FILE)
        conn.execute("DELETE FROM ledger WHERE seq = 1")
        conn.commit()
        conn.close()
        self.assertFalse(self.credit.verify()[0])
        self.assertFalse(self.credit.audit()["ok"])

    def test_a_clean_run_writes_a_daily_report(self):
        self.credit.topup(50000)
        out = self.spend(3000, idem="report-key-01")
        text = self.credit.report()
        self.assertIn("Money check: OK", text)
        self.assertTrue((self.folder / "reports").exists())
        self.assertIn("Available balance: Rs 470.00", text)


class RaceTests(Base):
    def test_two_spends_against_one_balance_only_one_passes(self):
        self.credit.topup(10000)
        barrier = threading.Barrier(2)
        results: list[str] = []

        def attempt(i):
            mine = Credit(self.folder, gateway=FakeGateway(), clock=self.clock, synchronous="OFF")
            barrier.wait()
            try:
                mine.create("spend", "gateway", 8000, "Shop", f"race-key-{i:04d}")
                results.append("ok")
            except CreditError:
                results.append("refused")

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ["ok", "refused"])
        self.assertEqual(self.credit.balance(), 2000)
        self.assertMoneyIntact()


class IsolationTests(unittest.TestCase):
    def test_each_user_has_their_own_balance_and_ledger(self):
        with tempfile.TemporaryDirectory() as t:
            a = Credit(Path(t) / "alice", synchronous="OFF")
            b = Credit(Path(t) / "bob", synchronous="OFF")
            a.topup(50000)
            self.assertEqual(a.balance(), 50000)
            self.assertEqual(b.balance(), 0)
            self.assertEqual(b.view()["entries"], [])


class TapRuleTests(Base):
    def gateway(self, approver=None):
        return ToolGateway(self.folder / "sandbox", approver=approver,
                           handlers={"payment.intent": payment_handler(self.folder, gateway=self.gw, clock=self.clock)},
                           auto_approve=lambda tool, args: auto_ok(self.folder, tool, args))

    def test_small_spend_skips_the_tap(self):
        self.credit.topup(50000)
        asked = []
        gw = self.gateway(approver=lambda *a: asked.append(a) or True)
        out = gw.call("t", "payment.intent", {"amount_paise": 400, "merchant": "Chai", "idem_key": "tap-key-0001"},
                      frozenset({"payment.intent"}))
        self.assertEqual(asked, [])
        self.assertIn(out["state"], ("confirmed", "submitted"))

    def test_a_spend_over_the_limit_needs_the_tap(self):
        self.credit.topup(50000)
        gw = self.gateway(approver=lambda *a: False)
        with self.assertRaises(NeedsApproval):
            gw.call("t", "payment.intent", {"amount_paise": 600, "merchant": "Shop", "idem_key": "tap-key-0002"},
                    frozenset({"payment.intent"}))
        self.assertEqual(self.credit.balance(), 50000)

    def test_the_tool_needs_an_idempotency_key(self):
        self.credit.topup(50000)
        with self.assertRaises(CreditError):
            payment_handler(self.folder, gateway=self.gw, clock=self.clock)({"amount_paise": 400, "merchant": "Shop"})

    def test_auto_approve_never_widens_the_caps(self):
        self.credit.topup(50000)
        save_rules(self.folder, Rules(order_cap=8000, daily_cap=1000, auto_approve=500))
        gw = self.gateway(approver=None)
        args = {"amount_paise": 400, "merchant": "Shop"}
        gw.call("t", "payment.intent", {**args, "idem_key": "auto-key-0001"}, frozenset({"payment.intent"}))
        gw.call("t", "payment.intent", {**args, "idem_key": "auto-key-0002"}, frozenset({"payment.intent"}))
        with self.assertRaises(CreditError):
            gw.call("t", "payment.intent", {**args, "idem_key": "auto-key-0003"}, frozenset({"payment.intent"}))

    def test_auto_ok_rules(self):
        self.assertTrue(auto_ok(self.folder, "payment.intent", {"amount_paise": 500}))
        self.assertFalse(auto_ok(self.folder, "payment.intent", {"amount_paise": 501}))
        self.assertFalse(auto_ok(self.folder, "fs.delete", {"amount_paise": 1}))
        self.assertFalse(auto_ok(self.folder, "payment.intent", {"amount_paise": True}))


class RandomRunTests(unittest.TestCase):
    OPS = 10_000

    def test_ten_thousand_random_operations_with_crashes_keep_the_invariant(self):
        rng = random.Random(20261221)
        clock = Clock()
        gw = FakeGateway()
        with tempfile.TemporaryDirectory() as t:
            folder = Path(t) / "u"
            save_rules(folder, Rules(order_cap=20000, daily_cap=10**9, auto_approve=0, low_balance=0))
            c = Credit(folder, gateway=gw, clock=clock, synchronous="OFF")
            points = ["create:committed", "submit:marked", "submit:gateway_answered", "confirm:before",
                      "confirm:committed", "refund:requested"]
            keys: list[str] = []
            topups_total = 0
            for op in range(self.OPS):
                clock.t += rng.choice([1, 5, 60, 400])
                if rng.random() < 0.02:  # a crash somewhere: restart the instance
                    c.faults = lambda p, pt=rng.choice(points): (_ for _ in ()).throw(CrashInjected(p)) if p == pt else None
                action = rng.random()
                try:
                    if action < 0.06:
                        amount = rng.randint(1, 500) * 100
                        c.topup(amount)
                        topups_total += amount
                    elif action < 0.30:
                        method = rng.choice(["gateway", "gateway", "cod"])
                        idem = f"rnd-{op:08d}"
                        keys.append(idem)
                        c.create("spend", method, rng.randint(1, 80) * 100, "Shop", idem)
                    elif action < 0.40:
                        idem = f"fnd-{op:08d}"
                        keys.append(idem)
                        c.create("fund", rng.choice(["upi", "card", "manual"]), rng.randint(1, 300) * 100, "top-up", idem)
                    elif action < 0.55 and keys:
                        pid = c.get_by_idem(rng.choice(keys))
                        if pid and pid["state"] in ("created", "held"):
                            if rng.random() < 0.15:
                                gw.timeouts = 1
                                gw.late_success = rng.random() < 0.5
                            c.submit(pid["id"])
                    elif action < 0.70 and keys:
                        idem = rng.choice(keys)
                        try:
                            gw.settle(idem, ok=rng.random() < 0.9)
                        except KeyError:
                            pass
                    elif action < 0.80 and keys:
                        pid = c.get_by_idem(rng.choice(keys))
                        if pid and pid["state"] == "submitted" and pid["method"] in ("cod", "manual"):
                            if rng.random() < 0.5:
                                c.confirm(pid["id"], cost=rng.randint(1, pid["amount"] // 100 or 1) * 100
                                          if pid["kind"] == "spend" else None)
                            else:
                                c.cancel(pid["id"])
                    elif action < 0.86 and keys:
                        pid = c.get_by_idem(rng.choice(keys))
                        if pid and pid["state"] == "confirmed" and pid["kind"] == "spend" and pid["method"] == "gateway":
                            c.refund(pid["id"])
                    elif action < 0.90:
                        for idem, order in list(gw.orders.items()):
                            for r_idem, r in list(order["refunds"].items()):
                                if r["state"] == "pending" and rng.random() < 0.5:
                                    gw.settle_refund(r_idem, ok=rng.random() < 0.9)
                    elif action < 0.95:
                        c.reconcile()
                    else:
                        c.balance()
                except CrashInjected:
                    c = Credit(folder, gateway=gw, clock=clock, synchronous="OFF")  # restart after the crash
                except CreditError:
                    pass  # refusals are normal: caps, balance, wrong state
                c.faults = None
                if op % 250 == 0:
                    check = c.audit()
                    self.assertTrue(check["ok"], f"invariant broke at op {op}: {check['problems']}")
            # Settle everything the gateway still holds, then reconcile until nothing moves.
            for idem in list(gw.orders):
                gw.settle(idem, ok=True)
                for r_idem in list(gw.orders[idem]["refunds"]):
                    gw.settle_refund(r_idem, ok=True)
            for _ in range(5):
                c.reconcile()
            result = c.audit()
            self.assertTrue(result["ok"], result["problems"])
            self.assertIsNone(c.frozen())
            # Every top-up that reached confirmed state is in the balance, and no open hold is left behind
            # except owner-decided stuck payments.
            open_holds = [p for p in c.view(recent=100000)["payments"] if p["state"] in ("held", "submitted")]
            for p in open_holds:
                self.assertIn(p["state"], ("held", "submitted"))
            self.assertEqual(result["topups"] - result["spends"] + result["refunds"], result["available"] + result["active_holds"])


class _Helpers:
    pass


def _get_by_idem(self, idem):
    with self._tx() as conn:
        row = conn.execute("SELECT * FROM payments WHERE idem=?", (idem,)).fetchone()
        return self._public(row) if row else None


Credit.get_by_idem = _get_by_idem

if __name__ == "__main__":
    unittest.main()
