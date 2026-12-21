"""Language switch, text size, and the read-only Notifications screen. Fakes only; nothing leaves this computer."""
import io
import json
import tempfile
import unittest
import urllib.error

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QPushButton

from mahiki_desktop import api as api_module
from mahiki_desktop import i18n
from mahiki_desktop.api import NOTIFY_NO_ROUTE, HttpApi, MockApi, NotifyContact
from mahiki_desktop.store import load_settings, save_settings
from mahiki_desktop.views.notifications_view import NotificationsScreen, contact_line
from tests.test_ui import make_window

app = QApplication.instance() or QApplication([])


class _Resp:
    def __init__(self, raw):
        self.raw = raw

    def read(self, n=-1):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FakeOpener:
    def __init__(self, status=200, body=None):
        self.status, self.body = status, body if body is not None else {}

    def open(self, req, timeout=None):
        if self.status == 200:
            return _Resp(json.dumps(self.body).encode())
        raise urllib.error.HTTPError(req.full_url, self.status, "x", {}, io.BytesIO(b'{"error": "no"}'))


class LanguageTests(unittest.TestCase):
    def tearDown(self):
        i18n.apply_language(app, "en")

    def test_hindi_is_translated_once_installed(self):
        self.assertTrue(i18n.apply_language(app, "hi"))
        self.assertEqual(i18n.tr("Chat"), "चैट")

    def test_english_is_the_default_and_has_no_translator(self):
        i18n.apply_language(app, "hi")
        i18n.apply_language(app, "en")
        self.assertEqual(i18n.tr("Chat"), "Chat")

    def test_an_unknown_language_falls_back_to_english(self):
        self.assertEqual(i18n.valid_language("fr"), "en")

    def test_a_missing_translation_file_says_so(self):
        real = i18n.TRANSLATIONS
        with tempfile.TemporaryDirectory() as empty:
            i18n.TRANSLATIONS = __import__("pathlib").Path(empty)
            try:
                self.assertFalse(i18n.apply_language(app, "hi"))
                self.assertEqual(i18n.tr("Chat"), "Chat")
            finally:
                i18n.TRANSLATIONS = real


class HindiCoverageTests(unittest.TestCase):
    def tearDown(self):
        i18n.apply_language(app, "en")

    def test_main_labels_show_in_hindi(self):
        i18n.apply_language(app, "hi")
        from mahiki_desktop.views.sign_in import SignInView
        self.assertEqual(i18n.tr("Send"), "भेजें")
        self.assertEqual(i18n.tr("Deny"), "अस्वीकार करें")
        sign_in = SignInView()
        self.assertEqual(sign_in.button.text(), i18n.tr("Continue"))

    def test_every_wrapped_string_has_a_hindi_translation(self):
        import re
        from pathlib import Path
        views = Path(i18n.__file__).parent / "views"
        wanted = set()
        for f in views.glob("*.py"):
            wanted.update(re.findall(r'tr\("((?:[^"\\]|\\.)+)"\)', f.read_text(encoding="utf-8")))
        i18n.apply_language(app, "hi")
        untranslated = [s for s in wanted if i18n.tr(s) == s]
        self.assertEqual(untranslated, [], "strings with no Hindi text yet")


class TextSizeTests(unittest.TestCase):
    def setUp(self):
        self.start = QApplication.font()

    def tearDown(self):
        app.setFont(self.start)
        i18n.apply_text_size(app, "normal")
        app.setFont(self.start)

    def test_large_and_extra_large_are_bigger_than_normal(self):
        i18n.apply_text_size(app, "normal")
        normal = app.font().pointSizeF()
        i18n.apply_text_size(app, "large")
        large = app.font().pointSizeF()
        i18n.apply_text_size(app, "xlarge")
        xlarge = app.font().pointSizeF()
        self.assertGreater(large, normal)
        self.assertGreater(xlarge, large)

    def test_going_back_to_normal_restores_the_system_size(self):
        i18n.apply_text_size(app, "normal")
        base = app.font().pointSizeF()
        i18n.apply_text_size(app, "xlarge")
        i18n.apply_text_size(app, "normal")
        self.assertAlmostEqual(app.font().pointSizeF(), base)

    def test_a_system_font_change_becomes_the_new_base(self):
        i18n.apply_text_size(app, "normal")
        bigger = QApplication.font()
        bigger.setPointSizeF(bigger.pointSizeF() + 10)
        app.setFont(bigger)
        i18n.apply_text_size(app, "large")
        self.assertGreater(app.font().pointSizeF(), bigger.pointSizeF())


class SettingsRoundTripTests(unittest.TestCase):
    def test_language_and_text_size_are_saved_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = QSettings(f"{tmp}/s.ini", QSettings.Format.IniFormat)
            s = load_settings(qs)
            s.language, s.text_size = "hi", "large"
            save_settings(qs, s)
            again = load_settings(qs)
            self.assertEqual((again.language, again.text_size), ("hi", "large"))

    def test_bad_stored_values_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            qs = QSettings(f"{tmp}/s.ini", QSettings.Format.IniFormat)
            qs.setValue("ui/language", "klingon")
            qs.setValue("ui/text_size", "gigantic")
            s = load_settings(qs)
            self.assertEqual((s.language, s.text_size), ("en", "normal"))


class NotificationsTests(unittest.TestCase):
    def setUp(self):
        self.real = api_module._OPENER

    def tearDown(self):
        api_module._OPENER = self.real

    def client(self):
        api = HttpApi("http://127.0.0.1:8765", device_key="dk_test_device_1")
        api._token = "t_test"
        return api

    def test_an_old_server_without_the_route_gets_a_clear_message(self):
        api_module._OPENER = FakeOpener(status=404)
        with self.assertRaises(api_module.ApiError) as caught:
            self.client().notify_contacts()
        self.assertEqual(str(caught.exception), NOTIFY_NO_ROUTE)

    def test_only_the_last_four_digits_are_kept(self):
        api_module._OPENER = FakeOpener(body={"contacts": [
            {"name": "Asha", "enabled": True, "channel": "whatsapp", "phone_tail": "+919876543210",
             "language": "hi", "quiet_start": "22:00", "quiet_end": "07:00", "calls": True,
             "calls_respect_quiet": True}, "not a contact"]})
        [asha] = self.client().notify_contacts()
        self.assertEqual(asha.phone_tail, "3210")
        self.assertEqual(asha.name, "Asha")

    def test_a_line_names_the_channel_language_and_quiet_hours(self):
        line = contact_line(NotifyContact("Asha", True, "whatsapp", "3210", "hi", "22:00", "07:00", True, True))
        for part in ("WhatsApp", "ending 3210", "Hindi", "22:00 to 07:00", "waits for quiet hours"):
            self.assertIn(part, line)

    def test_a_person_with_alerts_off_is_said_so(self):
        self.assertEqual(contact_line(NotifyContact("Ravi", False, "sms", "", "en", "", "", False, False)),
                         "Ravi: alerts off.")

    def test_the_screen_is_read_only(self):
        screen = NotificationsScreen()
        self.assertEqual([b.text() for b in screen.findChildren(QPushButton)], ["Refresh"])

    def test_empty_family_says_so(self):
        screen = NotificationsScreen()
        screen.show_contacts([])
        self.assertIn("No family members", screen.lines.item(0).text())

    def test_mock_mode_shows_sample_people(self):
        self.assertEqual([c.name for c in MockApi().notify_contacts()], ["Asha", "Ravi"])

    def test_the_window_refreshes_the_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            win = make_window(tmp, "Asha")
            win.api.notify_contacts = lambda: [NotifyContact("Ravi", False, "sms", "", "en", "", "", False, False)]
            win.refresh_notifications()
            self.assertEqual(win.notifications_screen.lines.item(0).text(), "Ravi: alerts off.")


if __name__ == "__main__":
    unittest.main()
