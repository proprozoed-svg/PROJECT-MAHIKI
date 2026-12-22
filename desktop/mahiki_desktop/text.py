"""Labels that show text from the server or a model are always plain text.

A QLabel guesses rich text from what it is given, so a reply like "<b>x</b>" or an image tag could
render as markup. plain_label turns that guess off.
"""
import unicodedata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel


def plain_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


_JOINERS = "\u200c\u200d"  # needed by Hindi and by emoji; they cannot reorder or hide text


def reveal(text: str) -> str:
    """Shows invisible and text-direction characters as \\uXXXX, so an action cannot read differently
    from what runs. Display only: the hash sent with an approval is always taken from the raw text."""
    return "".join(
        f"\\u{ord(c):04X}" if c not in "\n\t" and c not in _JOINERS
        and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c
        for c in text)
