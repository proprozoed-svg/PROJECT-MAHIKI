"""Dark theme. Body text contrast is at least 4.5:1 and control edges at least 3:1 (WCAG 2.1 AA).

Text sizes come from the system font, not from this file, so a larger system text size is respected.
"""

BG = "#0f1218"
SURFACE = "#171c25"
SURFACE_2 = "#1f2632"
BORDER = "#66748c"  # 3.6:1 on the surface: control edges meet WCAG 1.4.11 (3:1)
TEXT = "#e6e9ef"
MUTED = "#a8b1c0"  # 7:1 or better on every surface, so small text stays readable
ACCENT = "#6ea8fe"
OK = "#4ade80"
WARN = "#f0b429"
DANGER = "#ff7b72"

def contrast_ratio(a: str, b: str) -> float:
    """WCAG contrast ratio between two #rrggbb colours, 1.0 to 21.0."""
    def lum(h: str) -> float:
        h = h.lstrip("#")
        parts = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        parts = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + 0.05) / (lo + 0.05)


QSS = f"""
* {{ color: {TEXT}; }}
QWidget {{ background: {BG}; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="title"] {{ font-weight: 600; }} /* size is set in style_title, relative to the system font */
QLabel[role="mono"] {{ font-family: monospace; background: {SURFACE_2}; padding: 8px; border-radius: 6px; }}
QLabel[role="warn"] {{ color: {WARN}; font-weight: 600; }}
QListWidget, QTextBrowser, QPlainTextEdit, QLineEdit {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px;
    selection-background-color: {ACCENT}; selection-color: {BG};
}}
QListWidget::item {{ padding: 8px; border-radius: 6px; }}
QListWidget::item:selected {{ background: {SURFACE_2}; color: {TEXT}; }}
QListWidget::item:selected:active {{ background: {SURFACE_2}; color: {TEXT}; }}
QListWidget::item:selected:!active {{ background: {SURFACE_2}; color: {TEXT}; }}
QListWidget#nav {{ background: {SURFACE}; border: none; min-width: 180px; max-width: 220px; }}
QListWidget#nav::item {{ padding: 12px 14px; }}
QPushButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 10px 18px;
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:focus {{ border: 2px solid {ACCENT}; }}
QPushButton:disabled {{ color: {MUTED}; }}
QPushButton[role="primary"] {{ background: {ACCENT}; color: {BG}; font-weight: 600; border: none; }}
QPushButton[role="primary"]:disabled {{ background: {SURFACE_2}; color: {MUTED}; border: 1px solid {BORDER}; }}
QPushButton[role="danger"] {{ border-color: {DANGER}; color: {DANGER}; }}
QFrame[role="card"] {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
QStatusBar {{ background: {SURFACE}; color: {MUTED}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus, QListWidget:focus {{ border: 2px solid {ACCENT}; }}
QScrollArea {{ background: {BG}; }}
"""


def apply(app) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)


def style_title(label) -> None:
    """Bold and 40% larger than the system text. Relative, so it grows with the system font."""
    from PySide6.QtWidgets import QApplication

    base = QApplication.font().pointSizeF()
    font = label.font()
    font.setBold(True)
    font.setPointSizeF((base if base > 0 else 10.0) * 1.4)
    label.setFont(font)
