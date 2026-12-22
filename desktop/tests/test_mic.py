"""Mic indicator, one-tap listen kill switch, and push-to-talk as the default. No audio: a fake backend only."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.mic import DEFAULT_MODE, OFF, PUSH_TO_TALK, MicState, indicator_text  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.voice_view import VoiceView  # noqa: E402
from mahiki_desktop.voice import FakeSpeechBackend  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)

TEST_KEY_PROMPT = lambda: "k_test_user_key"


class MicStateTests(unittest.TestCase):
    def test_push_to_talk_is_the_default_and_the_mic_is_closed_at_start(self):
        mic = MicState()
        self.assertEqual(DEFAULT_MODE, PUSH_TO_TALK)
        snap = mic.snapshot()
        self.assertEqual(snap.mode, PUSH_TO_TALK)
        self.assertFalse(snap.open)
        self.assertEqual(indicator_text(snap), "Mic: ready. Hold to talk.")

    def test_an_unknown_mode_falls_back_to_the_default(self):
        self.assertEqual(MicState("always_on").snapshot().mode, PUSH_TO_TALK)

    def test_press_opens_the_mic_and_release_closes_it(self):
        mic = MicState()
        gen = mic.request_open()
        self.assertIsNotNone(gen)
        self.assertTrue(mic.snapshot().open)
        self.assertEqual(indicator_text(mic.snapshot()), "Mic: ON. Listening now.")
        self.assertTrue(mic.allowed(gen))
        mic.release()
        self.assertFalse(mic.snapshot().open)
        self.assertFalse(mic.allowed(gen), "a released press is no longer allowed to keep the mic open")

    def test_one_tap_off_closes_the_mic_and_refuses_new_presses(self):
        mic = MicState()
        gen = mic.request_open()
        mic.switch_off()
        snap = mic.snapshot()
        self.assertEqual(snap.mode, OFF)
        self.assertFalse(snap.open)
        self.assertFalse(snap.listening_allowed)
        self.assertEqual(indicator_text(snap), "Mic: off. Listening is turned off.")
        self.assertIsNone(mic.request_open(), "no press opens the mic while listening is off")
        self.assertFalse(mic.still_current(gen), "a press that was opening before the switch-off is cancelled")

    def test_switch_on_returns_to_push_to_talk_without_opening_the_mic(self):
        mic = MicState()
        mic.switch_off()
        mic.switch_on()
        snap = mic.snapshot()
        self.assertEqual(snap.mode, PUSH_TO_TALK)
        self.assertFalse(snap.open)
        self.assertIsNotNone(mic.request_open())

    def test_release_does_not_cancel_a_press_that_is_still_opening(self):
        mic = MicState()
        gen = mic.request_open()
        mic.release()
        self.assertTrue(mic.still_current(gen), "a quick tap must not be mistaken for a kill switch")

    def test_listeners_hear_every_change(self):
        mic = MicState()
        seen = []
        mic.subscribe(lambda s: seen.append((s.mode, s.open)))
        mic.request_open()
        mic.release()
        mic.switch_off()
        mic.switch_on()
        self.assertEqual(seen, [(PUSH_TO_TALK, True), (PUSH_TO_TALK, False), (OFF, False), (PUSH_TO_TALK, False)])


class SecurityRegressionTests(unittest.TestCase):
    """Fixes from the security check of PR #39 (probes V03, V08, V13)."""

    def test_an_old_press_cannot_release_a_newer_open_mic(self):
        mic = MicState()
        old = mic.request_open()
        mic.switch_off()
        mic.switch_on()
        new = mic.request_open()
        mic.release(old)
        self.assertTrue(mic.snapshot().open, "a stale release must not close the newer press's mic")
        self.assertTrue(mic.allowed(new))

    def test_a_press_is_still_current_after_release_but_not_after_switch_off(self):
        mic = MicState()
        press = mic.request_open()
        mic.release(press)
        self.assertTrue(mic.still_current(press), "words from a released press still count")
        mic.switch_off()
        self.assertFalse(mic.still_current(press))
        mic.switch_on()
        self.assertFalse(mic.still_current(press), "switching back on does not revive an old press")

    def test_a_start_that_is_no_longer_wanted_does_not_listen(self):
        backend = FakeSpeechBackend()
        with self.assertRaises(RuntimeError):
            backend.start(still_wanted=lambda: False)
        self.assertFalse(backend.listening)

    def test_clearing_the_voice_transcript_at_sign_out(self):
        view = VoiceView(FakeSpeechBackend(transcript="private words"), SyncRunner(), MicState())
        view.talk.pressed.emit()
        view.talk.released.emit()
        self.assertEqual(view.transcript_text(), "private words")
        view.clear_transcript()
        self.assertEqual(view.transcript_text(), "")


class MicVoiceScreenTests(unittest.TestCase):
    def test_press_with_listening_off_does_not_start_the_backend(self):
        mic = MicState()
        backend = FakeSpeechBackend()
        view = VoiceView(backend, SyncRunner(), mic)
        mic.switch_off()
        view.talk.pressed.emit()
        self.assertFalse(backend.listening)
        self.assertIn("Listening is off", view.status.text())

    def test_switch_off_while_listening_closes_the_microphone_at_once(self):
        mic = MicState()
        backend = FakeSpeechBackend(transcript="should be thrown away")
        view = VoiceView(backend, SyncRunner(), mic)
        view.talk.pressed.emit()
        self.assertTrue(backend.listening)
        self.assertTrue(mic.snapshot().open)
        self.assertIn("ON", view.mic_label.text())
        view.listen_toggle.click()  # the one tap
        self.assertFalse(backend.listening, "the stream is closed as soon as listening is turned off")
        self.assertEqual(view.transcript_text(), "", "a kill discards the transcript")
        self.assertIn("off", view.mic_label.text().lower())
        self.assertEqual(view.listen_toggle.text(), "Turn listening on")

    def test_talk_works_again_after_switching_back_on(self):
        mic = MicState()
        backend = FakeSpeechBackend(transcript="hello again")
        view = VoiceView(backend, SyncRunner(), mic)
        view.listen_toggle.click()
        view.listen_toggle.click()
        self.assertEqual(mic.snapshot().mode, PUSH_TO_TALK)
        view.talk.pressed.emit()
        view.talk.released.emit()
        self.assertEqual(view.transcript_text(), "hello again")
        self.assertFalse(mic.snapshot().open)


class MicWindowTests(unittest.TestCase):
    def test_status_bar_indicator_and_switch_share_the_voice_screen_state(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        self.assertIs(win.voice_view.mic, win.mic)
        self.assertIn("ready", win.mic_badge.text())
        self.assertEqual(win.mic_switch.text(), "Turn listening off")
        win._toggle_mic()
        self.assertEqual(win.mic.snapshot().mode, OFF)
        self.assertIn("off", win.mic_badge.text().lower())
        self.assertEqual(win.mic_switch.text(), "Turn listening on")
        self.assertEqual(win.voice_view.listen_toggle.text(), "Turn listening on")
        win._toggle_mic()
        self.assertEqual(win.mic.snapshot().mode, PUSH_TO_TALK)


if __name__ == "__main__":
    unittest.main()
