"""Optional speech engine: faster-whisper and sounddevice, faked. Nothing real is recorded or loaded."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import Settings  # noqa: E402
from mahiki_desktop.store import load_settings, make_qsettings, save_settings  # noqa: E402
from mahiki_desktop.views.settings_view import SettingsView  # noqa: E402
from mahiki_desktop.views.voice_view import VoiceView  # noqa: E402
from mahiki_desktop.voice import (INSTALL_HINT, FakeSpeechBackend, FasterWhisperBackend, NoSpeechBackend,  # noqa: E402
                                  build_voice_backend)

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def _modules(*, missing=(), transcript="turn on the lamp", fail_stream=False):
    """A fake import_module. Names in `missing` raise ImportError, as if the package were not installed."""
    record = {"streams": [], "models": []}

    class Stream:
        def __init__(self, samplerate, channels, dtype, callback):
            if fail_stream:
                raise OSError("no input device")
            self.callback = callback
            record["streams"].append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def close(self):
            self.closed = True

    class Segment:
        def __init__(self, text):
            self.text = text

    class Model:
        def __init__(self, name, device, compute_type):
            record["models"].append(name)

        def transcribe(self, audio):
            record["audio_len"] = len(audio)
            return [Segment(" " + transcript + " "), Segment("")], None

    fakes = {
        "faster_whisper": type("FW", (), {"WhisperModel": Model}),
        "sounddevice": type("SD", (), {"InputStream": Stream}),
        "numpy": type("NP", (), {"asarray": staticmethod(lambda xs, dtype: list(xs))}),
    }

    def import_module(name):
        if name in missing:
            raise ImportError(name)
        if name not in fakes:
            raise ImportError(name)
        return fakes[name]

    return import_module, record


class MissingPackageTests(unittest.TestCase):
    def test_missing_packages_say_exactly_what_to_install_and_nothing_crashes(self):
        backend = FasterWhisperBackend("base", import_module=_modules(missing=("faster_whisper",))[0])
        self.assertFalse(backend.available())
        reason = backend.unavailable_reason()
        self.assertIn("faster-whisper", reason)
        self.assertIn(INSTALL_HINT, reason)
        with self.assertRaises(RuntimeError) as caught:
            backend.start()
        self.assertEqual(str(caught.exception), reason)

    def test_the_voice_screen_shows_the_install_command_and_turns_the_button_off(self):
        backend = FasterWhisperBackend("base", import_module=_modules(missing=("sounddevice",))[0])
        view = VoiceView(backend)
        self.assertFalse(view.talk.isEnabled())
        self.assertIn(INSTALL_HINT, view.status.text())
        view.talk.pressed.emit()  # pressing a disabled-by-reason button does nothing
        self.assertNotIn("Listening", view.status.text())


class RecordingTests(unittest.TestCase):
    def test_push_to_talk_records_then_transcribes_with_the_chosen_model(self):
        import_module, record = _modules(transcript="turn on the lamp")
        backend = FasterWhisperBackend("small", import_module=import_module)
        self.assertTrue(backend.available())
        backend.start()
        self.assertTrue(record["streams"][0].started)
        record["streams"][0].callback([[0.5], [-0.5]], 2, None, None)  # one audio chunk from the device
        self.assertGreater(backend.level(), 0.0)
        text = backend.stop()
        self.assertEqual(text, "turn on the lamp")
        self.assertEqual(record["models"], ["small"])
        self.assertTrue(record["streams"][0].stopped and record["streams"][0].closed)
        self.assertEqual(backend.level(), 0.0)

    def test_no_audio_gives_an_empty_transcript(self):
        import_module, _ = _modules()
        backend = FasterWhisperBackend("base", import_module=import_module)
        backend.start()
        self.assertEqual(backend.stop(), "")

    def test_a_microphone_that_will_not_open_is_reported_not_raised_as_a_crash(self):
        import_module, _ = _modules(fail_stream=True)
        backend = FasterWhisperBackend("base", import_module=import_module)
        with self.assertRaises(RuntimeError) as caught:
            backend.start()
        self.assertIn("microphone could not start", str(caught.exception))
        view = VoiceView(backend)
        view.talk.pressed.emit()
        self.assertIn("microphone could not start", view.status.text())


class BuilderAndSettingsTests(unittest.TestCase):
    def test_off_by_default_and_mock_mode_uses_the_fake(self):
        self.assertIsInstance(build_voice_backend("none", "base", mock=False), NoSpeechBackend)
        self.assertIsInstance(build_voice_backend("faster-whisper", "small", mock=True), FakeSpeechBackend)
        backend = build_voice_backend("faster-whisper", "small", mock=False)
        self.assertIsInstance(backend, FasterWhisperBackend)
        self.assertEqual(backend.model_name, "small")
        self.assertEqual(Settings().speech_engine, "none")

    def test_the_speech_choice_is_saved_and_an_unknown_engine_falls_back_to_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = make_qsettings(os.path.join(tmp, "s.ini"))
            save_settings(qs, Settings(speech_engine="faster-whisper", speech_model="small"))
            loaded = load_settings(qs)
            self.assertEqual((loaded.speech_engine, loaded.speech_model), ("faster-whisper", "small"))
            qs.setValue("speech/engine", "cloud-magic")
            self.assertEqual(load_settings(qs).speech_engine, "none")

    def test_settings_screen_saves_the_engine_and_model_name(self):
        view = SettingsView()
        view.load(Settings())
        self.assertEqual(view.speech_engine.currentData(), "none")
        view.speech_engine.setCurrentIndex(view.speech_engine.findData("faster-whisper"))
        view.speech_model.setText("medium")
        captured = []
        view.saved.connect(captured.append)
        view._save()
        self.assertEqual(captured[0].speech_engine, "faster-whisper")
        self.assertEqual(captured[0].speech_model, "medium")


if __name__ == "__main__":
    unittest.main()
