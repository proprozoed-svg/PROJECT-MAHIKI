"""Small windows and keyboard use: every screen at 800x600, nothing cut off, every control reachable."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtWidgets import (QAbstractButton, QAbstractScrollArea, QApplication, QComboBox,  # noqa: E402
                               QLabel, QLineEdit, QListWidget, QPlainTextEdit, QScrollArea, QWidget)

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)
SMALL = (800, 600)


def _inside_a_scroll_area(widget: QWidget, window: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None and parent is not window:
        if isinstance(parent, (QScrollArea, QAbstractScrollArea)):
            return True
        parent = parent.parentWidget()
    return False


def _clipped(window: MainWindow) -> list[str]:
    """Visible controls whose box leaves the window, or whose wrapped text is taller than its box."""
    problems = []
    frame = window.rect()
    for widget in window.findChildren(QWidget):
        if not widget.isVisible() or widget is window:
            continue
        name = widget.accessibleName() or widget.objectName() or type(widget).__name__
        if isinstance(widget, QLabel) and widget.wordWrap() and widget.text():
            needed = widget.heightForWidth(widget.width())
            if needed > 0 and needed > widget.height() + 2:
                problems.append(f"{name}: wrapped text needs {needed} px, box has {widget.height()} px")
        if _inside_a_scroll_area(widget, window):
            continue  # a scroll area holds long content on purpose
        top_left = widget.mapTo(window, QPoint(0, 0))
        box = QRect(top_left, widget.size())
        if not frame.contains(box):
            problems.append(f"{name}: box {box.getRect()} is outside the {frame.width()}x{frame.height()} window")
    return problems


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class ContrastTests(unittest.TestCase):
    def test_body_and_muted_text_meet_7_to_1_on_every_surface(self):
        for fg in (theme.TEXT, theme.MUTED):
            for bg in (theme.BG, theme.SURFACE, theme.SURFACE_2):
                self.assertGreaterEqual(theme.contrast_ratio(fg, bg), 7.0, f"{fg} on {bg}")

    def test_the_focus_ring_is_the_accent_colour_and_clears_3_to_1_on_the_background(self):
        self.assertGreaterEqual(theme.contrast_ratio(theme.ACCENT, theme.BG), 3.0)
        self.assertIn(f"border: 2px solid {theme.ACCENT}", theme.QSS)


class SmallWindowTests(unittest.TestCase):
    def _window(self):
        tmp = tempfile.mkdtemp()
        qs = make_qsettings(os.path.join(tmp, "s.ini"))
        qs.setValue("welcome/seen", True)  # the first-run dialog would cover the screens under test
        win = MainWindow(qs, runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win._enter_app()
        win.resize(*SMALL)
        win.show()
        APP.processEvents()
        return win

    def test_the_window_cannot_be_made_smaller_than_800_by_600(self):
        win = self._window()
        self.assertEqual((win.minimumWidth(), win.minimumHeight()), SMALL)

    def test_every_screen_fits_at_800_by_600_and_nothing_is_cut_off(self):
        win = self._window()
        failures = {}
        for row, name in enumerate(NAV):
            win.nav.setCurrentRow(row)
            APP.processEvents()
            problems = _clipped(win)
            if problems:
                failures[name] = problems
        self.assertEqual(failures, {}, "screens cut off at 800x600")

    def test_every_control_on_every_screen_can_take_the_keyboard(self):
        win = self._window()
        self.assertNotEqual(win.nav.focusPolicy(), Qt.FocusPolicy.NoFocus)
        missing = {}
        for row, name in enumerate(NAV):
            win.nav.setCurrentRow(row)
            APP.processEvents()
            page = win.sections.currentWidget()
            for widget in page.findChildren(QWidget):
                if not widget.isVisible() or not isinstance(widget, (QAbstractButton, QLineEdit, QPlainTextEdit,
                                                                     QListWidget, QComboBox)):
                    continue
                if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
                    missing.setdefault(name, []).append(widget.accessibleName() or type(widget).__name__)
        self.assertEqual(missing, {}, "controls the keyboard cannot reach")

    def test_each_screen_has_a_ctrl_number_shortcut(self):
        win = self._window()
        shortcuts = {action.shortcut().toString() for action in win.findChildren(QAction)}
        for i in range(1, min(len(NAV), 9) + 1):  # Policy is the tenth screen: reached by clicking, no Ctrl key
            self.assertIn(f"Ctrl+{i}", shortcuts)


if __name__ == "__main__":
    unittest.main()
