"""Credit screen and heat badge. Read only. Fake server replies, no real money, nothing sent anywhere."""
import io
import json
import tempfile
import unittest
import urllib.error

from PySide6.QtWidgets import QApplication, QPushButton

from mahiki_desktop import api as api_module
from mahiki_desktop.api import (SERVER_TOO_OLD_CREDIT, ApiError, CreditView, HttpApi, MockApi, ServerStatus,
                                credit_from_json)
from mahiki_desktop.main_window import NAV
from mahiki_desktop.views.credit_view import CreditScreen, credit_sentences, rupees
from tests.test_ui import make_window

app = QApplication.instance() or QApplication([])

SAMPLE = {
    "currency": "INR", "balance_paise": 45000, "holds_open_paise": 5000, "low": False, "frozen": False,
    "invariant_ok": True, "chain_ok": True, "stuck": 1,
    "entries": [{"seq": 2, "ts": "2026-12-21T09:00:00Z", "kind": "topup", "amount_paise": 50000,
                 "ref": "r1", "note": "gift card"}, "not an entry"],
    "payments": [{"id": "p1", "kind": "order", "method": "cod", "amount": 5000, "merchant": "Shop",
                  "state": "confirmed", "cost": 3000, "refund_state": "", "reason": "", "deadline": ""}],
}


class FakeOpener:
    def __init__(self, status=200, body=None):
        self.status, self.body, self.requests = status, body if body is not None else {}, []

    def open(self, req, timeout=None):
        self.requests.append(req)
        if self.status == 200:
            return _Resp(json.dumps(self.body).encode())
        raise urllib.error.HTTPError(req.full_url, self.status, "x", {}, io.BytesIO(b'{"error": "no"}'))


class _Resp:
    def __init__(self, raw):
        self.raw = raw

    def read(self, n=-1):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def client(opener):
    api = HttpApi("http://127.0.0.1:8765", device_key="dk_test_device_1")
    api._token = "t_test"
    return api


class ParseTests(unittest.TestCase):
    def test_a_full_reply_is_read(self):
        view = credit_from_json(SAMPLE)
        self.assertEqual((view.balance_paise, view.holds_paise, view.stuck), (45000, 5000, 1))
        self.assertEqual(len(view.entries), 1)  # the non-object line is skipped
        self.assertEqual(view.entries[0].note, "gift card")
        self.assertEqual(view.payments[0].cost_paise, 3000)

    def test_missing_or_wrong_fields_fall_back_to_safe_values(self):
        view = credit_from_json({"balance_paise": "45000", "low": "yes", "invariant_ok": "maybe"})
        self.assertEqual(view.balance_paise, 0)  # a string is not a number
        self.assertFalse(view.low)  # only a real true counts
        self.assertIsNone(view.invariant_ok)  # unknown, not "fine"

    def test_a_missing_cost_stays_none(self):
        view = credit_from_json({"payments": [{"id": "p2", "amount": 100}]})
        self.assertIsNone(view.payments[0].cost_paise)


class TextTests(unittest.TestCase):
    def test_rupees(self):
        self.assertEqual(rupees(45000), "₹450.00")
        self.assertEqual(rupees(5), "₹0.05")
        self.assertEqual(rupees(-250), "-₹2.50")

    def test_warnings_are_said_in_words(self):
        view = CreditView(low=True, frozen=True, invariant_ok=False, chain_ok=False, stuck=2)
        text = " ".join(credit_sentences(view))
        for word in ("Low balance", "FROZEN", "FAILED", "History check", "waiting too long"):
            self.assertIn(word, text)

    def test_an_empty_history_says_so(self):
        self.assertIn("No credit history yet.", credit_sentences(CreditView()))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.real = api_module._OPENER

    def tearDown(self):
        api_module._OPENER = self.real

    def test_credit_is_a_get_on_the_read_route(self):
        opener = FakeOpener(body=SAMPLE)
        api_module._OPENER = opener
        view = client(opener).credit()
        self.assertEqual(view.balance_paise, 45000)
        self.assertEqual(opener.requests[0].get_method(), "GET")
        self.assertTrue(opener.requests[0].full_url.endswith("/api/v1/credit"))

    def test_an_old_server_gets_a_clear_message(self):
        api_module._OPENER = FakeOpener(status=404)
        with self.assertRaises(ApiError) as caught:
            client(api_module._OPENER).credit()
        self.assertEqual(str(caught.exception), SERVER_TOO_OLD_CREDIT)

    def test_heat_is_read_from_status_when_the_limiter_is_on(self):
        api_module._OPENER = FakeOpener(body={"server": {"up": True}, "thermal": {"enabled": True, "level": "hot"}})
        self.assertEqual(client(api_module._OPENER).status().heat, "hot")

    def test_heat_is_empty_when_the_limiter_is_off_or_unknown(self):
        self.assertEqual(api_module._heat_level({"enabled": False, "level": "hot"}), "")
        self.assertEqual(api_module._heat_level({"enabled": True, "level": "molten"}), "")
        self.assertEqual(api_module._heat_level(None), "")

    def test_mock_mode_has_sample_credit(self):
        self.assertEqual(MockApi().credit().balance_paise, 45000)


class ScreenTests(unittest.TestCase):
    def test_the_screen_has_only_a_refresh_button(self):
        screen = CreditScreen()
        self.assertEqual([b.text() for b in screen.findChildren(QPushButton)], ["Refresh"])

    def test_the_screen_shows_the_lines(self):
        screen = CreditScreen()
        screen.show_credit(credit_from_json(SAMPLE))
        self.assertGreater(screen.lines.count(), 3)
        self.assertIn("Read only", screen.status.text())

    def test_the_credit_tab_is_in_the_menu(self):
        self.assertEqual(NAV[-1], "Credit")

    def test_refresh_shows_the_server_reply_in_the_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win.api.credit = lambda: credit_from_json(SAMPLE)
            win.refresh_credit()
            self.assertIn("Balance you can spend now: ₹450.00.", win.credit_screen.lines.item(0).text())

    def test_a_refused_credit_call_shows_the_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")

            def refuse():
                raise ApiError(SERVER_TOO_OLD_CREDIT, status=404)

            win.api.credit = refuse
            win.refresh_credit()
            self.assertEqual(win.credit_screen.status.text(), SERVER_TOO_OLD_CREDIT)


class HeatBadgeTests(unittest.TestCase):
    def test_hot_shows_in_the_status_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._status_seen(ServerStatus(True, True, (), heat="hot"))
            self.assertFalse(win.heat_badge.isHidden())
            self.assertIn("hot", win.heat_badge.text())

    def test_no_heat_reported_hides_the_badge(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._status_seen(ServerStatus(True, True, (), heat=""))
            self.assertTrue(win.heat_badge.isHidden())


if __name__ == "__main__":
    unittest.main()
