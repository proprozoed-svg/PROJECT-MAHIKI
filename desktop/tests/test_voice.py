"""Voice screen skeleton: speech behind one interface, push to talk, meter, transcript. No audio."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.voice_view import VoiceView  # noqa: E402
from mahiki_desktop.voice import NO_ENGINE, FakeSpeechBackend, NoSpeechBackend  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class SpeechInterfaceTests(unittest.TestCase):
    def test_no_engine_is_unavailable_and_records_nothing(self):
        backend = NoSpeechBackend()
        self.assertFalse(backend.available())
        with self.assertRaises(RuntimeError) as caught:
            backend.start()
        self.assertEqual(str(caught.exception), NO_ENGINE)
        self.assertEqual(backend.stop(), "")

    def test_fake_backend_returns_its_script_only_while_listening(self):
        backend = FakeSpeechBackend(transcript="hello there", levels=[0.5])
        self.assertEqual(backend.stop(), "", "stop without start gives nothing")
        backend.start()
        self.assertEqual(backend.level(), 0.5)
        self.assertEqual(backend.stop(), "hello there")
        self.assertEqual(backend.stop(), "", "a second stop gives nothing")


class VoiceScreenTests(unittest.TestCase):
    def test_push_to_talk_adds_the_transcript_and_moves_the_meter(self):
        view = VoiceView(FakeSpeechBackend(transcript="remember I prefer short answers"))
        view.talk.pressed.emit()
        self.assertIn("Listening", view.status.text())
        view._tick()
        self.assertEqual(view.meter.value(), 20)
        view.talk.released.emit()
        self.assertEqual(view.transcript_text(), "remember I prefer short answers")
        self.assertEqual(view.meter.value(), 0)
        self.assertIn("Added to the transcript", view.status.text())

    def test_nothing_heard_adds_no_line(self):
        view = VoiceView(FakeSpeechBackend(transcript=""))
        view.talk.pressed.emit()
        view.talk.released.emit()
        self.assertEqual(view.transcript_text(), "")
        self.assertEqual(view.status.text(), "Nothing heard.")

    def test_without_an_engine_the_button_is_off_and_says_why(self):
        view = VoiceView(NoSpeechBackend())
        self.assertFalse(view.talk.isEnabled())
        self.assertIn("No speech engine", view.status.text())

    def test_the_voice_screen_is_the_last_section_and_uses_the_fake_in_mock_mode(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        self.assertIn("Voice", NAV)
        self.assertIs(win.sections.widget(NAV.index("Voice")), win.voice_view)
        self.assertIsInstance(win.voice_backend, FakeSpeechBackend)


if __name__ == "__main__":
    unittest.main()
