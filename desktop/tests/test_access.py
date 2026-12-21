"""Accessibility checks: contrast (WCAG 1.4.3 and 1.4.11), text that follows the system size, labels,
keyboard order and small-window layout. Runs on Qt offscreen."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import ApiError  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)


def luminance(hex_color):
    h = hex_color.lstrip("#")
    channels = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(a, b):
    hi, lo = sorted([luminance(a), luminance(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class ContrastTests(unittest.TestCase):
    def test_text_pairs_meet_4_5_to_1(self):
        for fg, bg in [(theme.TEXT, theme.BG), (theme.TEXT, theme.SURFACE), (theme.MUTED, theme.BG),
                       (theme.MUTED, theme.SURFACE), (theme.MUTED, theme.SURFACE_2), (theme.BG, theme.ACCENT),
                       (theme.WARN, theme.SURFACE), (theme.DANGER, theme.SURFACE_2), (theme.OK, theme.SURFACE),
                       (theme.ACCENT, theme.SURFACE)]:
            self.assertGreaterEqual(contrast(fg, bg), 4.5, f"{fg} on {bg}")

    def test_control_edges_meet_3_to_1(self):
        self.assertGreaterEqual(contrast(theme.BORDER, theme.SURFACE), 3.0)
        self.assertGreaterEqual(contrast(theme.BORDER, theme.BG), 3.0)
        self.assertGreaterEqual(contrast(theme.ACCENT, theme.SURFACE), 3.0)  # focus ring

    def test_selected_items_keep_their_own_colors_when_focused(self):
        # Without this, Qt paints the selection in its default blue with white text (about 3:1).
        self.assertIn("QListWidget::item:selected:active", theme.QSS)

    def test_stylesheet_does_not_pin_text_size(self):
        self.assertNotIn("font-size: 14px", theme.QSS)
        self.assertNotIn("* {{ font-size", theme.QSS)


class MainWindowAccessibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_font = QFont(APP.font())

    def tearDown(self):
        APP.setFont(self.base_font)  # the system font is restored for other tests
        self.tmp.cleanup()

    def build(self, font_scale=1.0):
        """Builds the window the way a user gets it: the system font is set before the window exists."""
        if font_scale != 1.0:
            big = QFont(self.base_font)
            big.setPointSizeF(self.base_font.pointSizeF() * font_scale)
            APP.setFont(big)
        qs = make_qsettings(os.path.join(self.tmp.name, f"s{font_scale}.ini"))
        self.win = MainWindow(qs, runner=SyncRunner(), mock=True)
        self.win.resize(760, 520)  # the smallest size the app allows
        self.win.show()
        APP.processEvents()
        self.addCleanup(self.win.close)
        return self.win

    def sign_in(self):
        self.win._enter_app()
        APP.processEvents()

    def test_text_follows_a_larger_system_font(self):
        normal = self.build(1.0)
        normal_pt = normal.chat.transcript.font().pointSizeF()
        normal.close()
        larger = self.build(1.6)
        self.assertGreater(larger.chat.transcript.font().pointSizeF(), normal_pt)

    def test_chat_input_grows_with_the_font(self):
        normal = self.build(1.0)
        normal_h = normal.chat.input.height()
        normal.close()
        larger = self.build(2.0)
        self.assertGreater(larger.chat.input.height(), normal_h)

    def test_sign_in_fields_have_visible_labels(self):
        self.build()
        texts = {w.text() for w in self.win.sign_in.findChildren(QLabel)}
        self.assertIn("Name", texts)
        self.assertIn("Key", texts)

    def test_settings_scrolls_in_a_short_window(self):
        self.build()
        self.sign_in()
        scroll = self.win.settings_view.findChild(QScrollArea)
        self.assertIsNotNone(scroll)
        self.assertTrue(scroll.widgetResizable())

    def test_settings_keyboard_order_is_rules_save_then_sign_out(self):
        self.build()
        self.sign_in()
        view = self.win.settings_view
        order = []
        w = view.rules_save
        for _ in range(12):  # labels in between are skipped by focus, but still in the chain
            w = w.nextInFocusChain()
            order.append(w)
        save_idx = next((i for i, x in enumerate(order) if x.text() == "Save"), None)
        out_idx = next((i for i, x in enumerate(order) if x.text() == "Sign out"), None)
        self.assertIsNotNone(save_idx)
        self.assertIsNotNone(out_idx)
        self.assertLess(save_idx, out_idx)

    def test_approve_and_deny_name_the_action(self):
        self.build()
        self.sign_in()
        self.win.chat.input.setPlainText("please write the todo file")
        self.win.chat._submit()
        APP.processEvents()
        buttons = [b for b in self.win.approvals.findChildren(QWidget) if b.accessibleName().startswith(("Approve", "Deny"))]
        names = sorted(b.accessibleName() for b in buttons)
        self.assertEqual(len(names), 2)
        self.assertIn("notes/todo.md", names[0])
        self.assertIn("notes/todo.md", names[1])

    def test_every_section_fits_the_smallest_window(self):
        self.build()
        self.sign_in()
        for i, _ in enumerate(NAV):
            self.win.nav.setCurrentRow(i)
            APP.processEvents()
            self.assertGreaterEqual(self.win.sections.currentWidget().width(), 500, NAV[i])


if __name__ == "__main__":
    unittest.main()
