"""Language and text size. Hindi comes from a Qt translation file (translations/mahiki_hi.qm).

Only text wrapped in tr() is translated. A language change takes effect after a restart, because the
screens are built once at start-up. Text size applies at once.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QCoreApplication, QTranslator
from PySide6.QtGui import QFont

LANGUAGES = (("en", "English"), ("hi", "हिन्दी (Hindi)"))
TEXT_SIZES = (("normal", "Normal", 1.0), ("large", "Large", 1.25), ("xlarge", "Extra large", 1.5))
TRANSLATIONS = Path(__file__).parent / "translations"
CONTEXT = "ui"

_translator: QTranslator | None = None
_base_font: QFont | None = None  # the font the system gives; the size is scaled from it
_ours: QFont | None = None  # the font this module last set, so a change made elsewhere is picked up as the new base


def tr(text: str) -> str:
    return QCoreApplication.translate(CONTEXT, text)


def valid_language(code: str) -> str:
    return code if code in dict(LANGUAGES) else "en"


def valid_text_size(key: str) -> str:
    return key if key in {k for k, _, _ in TEXT_SIZES} else "normal"


def apply_language(app, code: str) -> bool:
    """Installs the translation for `code`. Returns False when the file is missing (English is shown)."""
    global _translator
    if _translator is not None:
        app.removeTranslator(_translator)
        _translator = None
    code = valid_language(code)
    if code == "en":
        return True
    translator = QTranslator(app)
    if not translator.load(str(TRANSLATIONS / f"mahiki_{code}.qm")):
        return False
    app.installTranslator(translator)
    _translator = translator
    return True


def apply_text_size(app, key: str) -> None:
    global _base_font, _ours
    current = app.font()
    if _ours is None or current != _ours:  # first call, or the system font changed since we last set it
        _base_font = QFont(current)
    scale = {k: s for k, _, s in TEXT_SIZES}.get(valid_text_size(key), 1.0)
    font = QFont(_base_font)
    if _base_font.pointSizeF() > 0:
        font.setPointSizeF(_base_font.pointSizeF() * scale)
    elif _base_font.pixelSize() > 0:
        font.setPixelSize(int(_base_font.pixelSize() * scale))
    app.setFont(font)
    _ours = QFont(font)
