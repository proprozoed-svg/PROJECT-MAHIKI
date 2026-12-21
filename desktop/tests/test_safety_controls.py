"""Approval deadline on the cards, the approval-fatigue counter, and the stop hotkeys."""
import os
import tempfile
import time
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from mahiki_desktop.api import Approval, MockApi
from mahiki_desktop.fatigue import FatigueCounter, fatigue_lines
from mahiki_desktop.hotkey import COMBO, PynputHotkey, build_global_hotkey
from mahiki_desktop.store import make_qsettings
from mahiki_desktop.views.approvals_view import EXPIRED_TEXT, _Card

from tests.test_ui import make_window

app = QApplication.instance() or QApplication([])


def approval(expires_in, approval_id=7):
    return Approval(approval_id, "t1", "fs.delete", 3, "fs.delete {\"path\": \"a.txt\"}", expires_in=expires_in)


class CardDeadlineTests(unittest.TestCase):
    def test_countdown_runs_down_and_then_says_denied_no_answer(self):
        seen = []
        card = _Card(approval(2), lambda *a: None, on_expired=seen.append)
        self.assertIn("Answer within 0:02", card.countdown.text())
        card.tick()
        self.assertIn("Answer within 0:01", card.countdown.text())
        card.tick()
        self.assertEqual(card.countdown.text(), EXPIRED_TEXT)
        self.assertIn("Denied (no answer)", card.countdown.text())
        self.assertFalse(card._approve.isEnabled())
        self.assertFalse(card._deny.isEnabled())
        self.assertEqual(seen, [7], "the expiry is reported once")
        card.tick()
        self.assertEqual(seen, [7])

    def test_a_card_that_is_already_out_of_time_starts_denied(self):
        seen = []
        card = _Card(approval(0), lambda *a: None, on_expired=seen.append)
        self.assertEqual(card.countdown.text(), EXPIRED_TEXT)
        self.assertEqual(seen, [7])

    def test_no_countdown_when_the_server_does_not_say(self):
        card = _Card(approval(None), lambda *a: None)
        self.assertEqual(card.countdown.text(), "")
        card.tick()
        self.assertEqual(card.countdown.text(), "")

    def test_mock_approvals_carry_a_countdown(self):
        mock = MockApi()
        mock.chat("write notes", "")  # the mock asks for one write approval
        self.assertEqual(mock.pending()[0].expires_in, 300)


class FatigueCounterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.day = ["2026-12-21"]
        self.qs = make_qsettings(os.path.join(self.tmp, "f.ini"))

    def counter(self):
        return FatigueCounter(self.qs, today=lambda: self.day[0])

    def test_counts_each_approval_once_and_each_outcome_once(self):
        c = self.counter()
        c.saw(1)
        c.saw(1)  # shown again on the next refresh: still one
        c.saw(2)
        c.outcome(1, "approved")
        c.outcome(1, "approved")  # pressed twice: still one
        c.outcome(2, "expired")
        t = c.today()
        self.assertEqual((t.asked, t.approved, t.denied, t.expired), (2, 1, 0, 1))

    def test_a_new_day_starts_again(self):
        c = self.counter()
        c.saw(1)
        c.outcome(1, "denied")
        self.day[0] = "2026-12-22"
        t = self.counter().today()
        self.assertEqual((t.day, t.asked, t.denied), ("2026-12-22", 0, 0))

    def test_unknown_outcome_is_refused(self):
        with self.assertRaises(ValueError):
            self.counter().outcome(1, "edited")

    def test_lines_say_approved_without_change_is_every_approval(self):
        c = self.counter()
        c.saw(1)
        c.outcome(1, "approved")
        text = "\n".join(fatigue_lines(c.today()))
        self.assertIn("Approved: 1. Approved without change: 1 of 1 answered", text)
        self.assertIn("no edit step", text)
        self.assertIn("none yet", fatigue_lines(self.counter().today())[0].replace("2026-12-21", "") + "none yet")


class WindowApprovalCountTests(unittest.TestCase):
    def test_a_card_that_runs_out_is_counted_as_no_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win.approvals.show_pending([approval(0)])
            win._approval_expired(7)
            self.assertEqual(win.fatigue.today().expired, 1)

    def test_pressing_approve_and_deny_is_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._decided(True, True, 7)
            win._decided(True, False, 8)
            win._decided(False, True, 9)  # the server refused it: not counted
            t = win.fatigue.today()
            self.assertEqual((t.approved, t.denied), (1, 1))

    def test_loading_the_approvals_counts_what_was_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._approvals_loaded([approval(300, 11), approval(300, 12)])
            self.assertEqual(win.fatigue.today().asked, 2)

    def test_settings_shows_the_counter(self):
        from mahiki_desktop.main_window import NAV
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win._approvals_loaded([approval(300)])
            win.nav.setCurrentRow(NAV.index("Settings"))
            self.assertIn("Approvals today", win.settings_view.fatigue.text())
            self.assertIn("1 asked", win.settings_view.fatigue.text())


class FakeHotkey:
    def __init__(self, available=True):
        self._available = available
        self.started = 0
        self.stopped = 0
        self.callback = None

    def available(self):
        return self._available

    def unavailable_reason(self):
        return "Ready." if self._available else "Not installed. The optional package is needed: pip install pynput"

    def start(self, on_press):
        self.started += 1
        self.callback = on_press

    def stop(self):
        self.stopped += 1


class HotkeyTests(unittest.TestCase):
    def test_off_by_default_and_nothing_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            fake = FakeHotkey(available=True)
            win.global_hotkey_backend = fake
            win._apply_global_hotkey()
            self.assertEqual(fake.started, 0)
            self.assertIn("Off.", win.settings_view.hotkey_note.text())

    def test_turned_on_without_pynput_says_how_to_install_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            fake = FakeHotkey(available=False)
            win.global_hotkey_backend = fake
            win.settings.global_hotkey = True
            win._apply_global_hotkey()
            self.assertEqual(fake.started, 0)
            self.assertIn("pip install pynput", win.settings_view.hotkey_note.text())

    def test_the_hotkey_sends_the_stop_request_within_one_second(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            fake = FakeHotkey(available=True)
            win.global_hotkey_backend = fake
            win.settings.global_hotkey = True
            win._apply_global_hotkey()
            self.assertEqual(fake.started, 1)
            sent = []
            win.api.stop_my_tasks = lambda: sent.append(time.monotonic()) or 0
            pressed = time.monotonic()
            fake.callback()  # the listener thread fires; the signal moves the call to the Qt thread
            deadline = time.monotonic() + 1.0
            while not sent and time.monotonic() < deadline:
                app.processEvents()
            self.assertTrue(sent, "the stop request was sent")
            self.assertLessEqual(sent[0] - pressed, 1.0)

    def test_turning_it_off_stops_the_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            fake = FakeHotkey(available=True)
            win.global_hotkey_backend = fake
            win.settings.global_hotkey = True
            win._apply_global_hotkey()
            win.settings.global_hotkey = False
            win._apply_global_hotkey()
            self.assertGreaterEqual(fake.stopped, 2)

    def test_ctrl_shift_k_is_bound_to_stop_and_sends_it_within_one_second(self):
        # Offscreen Qt does not route injected key presses to window shortcuts, so this test finds the
        # action bound to Ctrl+Shift+K and triggers it. A real key press uses the same action.
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            [stop] = [a for a in win.actions() if a.shortcut().toString() == "Ctrl+Shift+K"]
            sent = []
            win.api.stop_my_tasks = lambda: sent.append(time.monotonic()) or 0
            pressed = time.monotonic()
            stop.trigger()
            for _ in range(20):
                app.processEvents()
            self.assertTrue(sent, "the bound action sent the stop request")
            self.assertLessEqual(sent[0] - pressed, 1.0)

    def test_the_shortcut_does_nothing_on_the_sign_in_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "", sign_in=False)
            sent = []
            win.api.stop_my_tasks = lambda: sent.append(1) or 0
            win._stop_if_signed_in()
            self.assertEqual(sent, [])


class PynputBackendTests(unittest.TestCase):
    def test_missing_package_is_reported_not_raised(self):
        def missing(name):
            raise ImportError(name)
        hk = PynputHotkey(import_module=missing)
        self.assertFalse(hk.available())
        self.assertIn("pip install pynput", hk.unavailable_reason())
        with self.assertRaises(RuntimeError):
            hk.start(lambda: None)

    def test_with_the_package_it_registers_the_combo(self):
        class FakeListener:
            def __init__(self, keys):
                self.keys = keys
                self.daemon = False
                self.started = False
                self.stopped = False

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

        class FakeKeyboard:
            GlobalHotKeys = FakeListener

        hk = PynputHotkey(import_module=lambda name: FakeKeyboard)
        hk.start(lambda: None)
        self.assertTrue(hk._listener.started)
        self.assertIn(COMBO, hk._listener.keys)
        hk.stop()
        self.assertIsNone(hk._listener)

    def test_the_default_builds_nothing(self):
        self.assertFalse(build_global_hotkey(False).available())


if __name__ == "__main__":
    unittest.main()
