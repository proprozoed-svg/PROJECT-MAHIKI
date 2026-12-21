"""Mahiki companion: static placeholder, four states driven by app events, hidden by a setting."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import Settings  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import load_settings, make_qsettings, save_settings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.companion import STATES, CompanionWidget  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class CompanionStateTests(unittest.TestCase):
    def test_starts_idle_and_each_state_is_named_for_screen_readers(self):
        companion = CompanionWidget()
        self.assertEqual(companion.state, "idle")
        for state in STATES:
            companion.set_state(state)
            self.assertEqual(companion.state, state)
            self.assertIn(state, companion.accessibleName())
            self.assertIn("Mahiki", companion.accessibleName())

    def test_an_unknown_state_is_refused(self):
        with self.assertRaises(ValueError):
            CompanionWidget().set_state("dancing")

    def test_each_state_paints_something_on_the_face(self):
        companion = CompanionWidget()
        for state in STATES:
            companion.set_state(state)
            image = QImage(companion.size(), QImage.Format.Format_ARGB32)
            image.fill(0)
            companion.render(image)
            pixels = {image.pixel(x, y) for x in range(0, image.width(), 4) for y in range(0, image.height(), 4)}
            self.assertGreater(len(pixels), 3, f"{state} should draw shapes, not a blank box")

    def test_speaking_settles_back_to_idle_after_a_moment(self):
        companion = CompanionWidget()
        companion.speak_then_settle()
        self.assertEqual(companion.state, "speaking")
        self.assertTrue(companion._timer.isActive())
        companion._timer.timeout.emit()  # what the timer does when it runs out
        self.assertEqual(companion.state, "idle")


class CompanionEventTests(unittest.TestCase):
    def _window(self):
        tmp = tempfile.mkdtemp()
        qs = make_qsettings(os.path.join(tmp, "s.ini"))
        qs.setValue("welcome/seen", True)
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win._enter_app()
        return win

    def test_holding_the_voice_button_shows_listening_and_releasing_shows_idle(self):
        win = self._window()
        win.voice_view.talk.pressed.emit()
        self.assertEqual(win.chat.companion.state, "listening")
        win.voice_view.talk.released.emit()
        self.assertEqual(win.chat.companion.state, "idle")

    def test_a_reply_shows_speaking_and_a_request_in_flight_shows_thinking(self):
        win = self._window()
        seen = []
        original = win.chat.set_busy
        win.chat.set_busy = lambda busy: (seen.append(win.chat.companion.state), original(busy))
        win.chat.input.setPlainText("hello")
        win.chat._submit()
        self.assertIn("thinking", seen, "the companion was thinking while the request ran")
        self.assertEqual(win.chat.companion.state, "speaking", "the reply arrived")

    def test_a_failed_request_returns_the_companion_to_idle(self):
        win = self._window()
        win.chat.companion.set_state("thinking")
        win._failed("Chat")("the server is down")
        self.assertEqual(win.chat.companion.state, "idle")

    def test_the_setting_hides_the_companion_and_is_saved(self):
        win = self._window()
        self.assertFalse(win.chat.companion.isHidden(), "shown by default")
        win.settings_view.load(Settings(show_companion=False))
        win.settings_view.show_companion.setChecked(False)
        captured = []
        win.settings_view.saved.connect(captured.append)
        win.settings_view._save()
        self.assertFalse(captured[0].show_companion)
        win._save_settings(captured[0])
        self.assertTrue(win.chat.companion.isHidden())

    def test_the_hide_choice_is_kept_between_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = make_qsettings(os.path.join(tmp, "s.ini"))
            save_settings(qs, Settings(show_companion=False))
            self.assertFalse(load_settings(qs).show_companion)
            self.assertTrue(load_settings(make_qsettings(os.path.join(tmp, "new.ini"))).show_companion)


if __name__ == "__main__":
    unittest.main()
