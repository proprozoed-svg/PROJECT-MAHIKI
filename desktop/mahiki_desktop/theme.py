"""Dark theme. Contrast is at least 4.5:1 for body text. Font sizes are 14 px and up for readability."""

BG = "#0f1218"
SURFACE = "#171c25"
SURFACE_2 = "#1f2632"
BORDER = "#2c3546"
TEXT = "#e6e9ef"
MUTED = "#a3adbd"
ACCENT = "#6ea8fe"
OK = "#4ade80"
WARN = "#f0b429"
DANGER = "#ff7b72"

QSS = f"""
* {{ font-size: 14px; color: {TEXT}; }}
QWidget {{ background: {BG}; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="title"] {{ font-size: 20px; font-weight: 600; }}
QLabel[role="mono"] {{ font-family: monospace; background: {SURFACE_2}; padding: 8px; border-radius: 6px; }}
QLabel[role="warn"] {{ color: {WARN}; font-weight: 600; }}
QListWidget, QTextBrowser, QPlainTextEdit, QLineEdit {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px;
    selection-background-color: {ACCENT}; selection-color: {BG};
}}
QListWidget::item {{ padding: 8px; border-radius: 6px; }}
QListWidget::item:selected {{ background: {SURFACE_2}; color: {TEXT}; }}
QListWidget#nav {{ background: {SURFACE}; border: none; min-width: 180px; max-width: 220px; }}
QListWidget#nav::item {{ padding: 12px 14px; }}
QPushButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 16px; min-height: 22px;
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:focus {{ border: 2px solid {ACCENT}; }}
QPushButton:disabled {{ color: {MUTED}; }}
QPushButton[role="primary"] {{ background: {ACCENT}; color: {BG}; font-weight: 600; border: none; }}
QPushButton[role="danger"] {{ border-color: {DANGER}; color: {DANGER}; }}
QFrame[role="card"] {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
QStatusBar {{ background: {SURFACE}; color: {MUTED}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border: 2px solid {ACCENT}; }}
"""


def apply(app) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
