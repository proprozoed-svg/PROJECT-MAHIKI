"""Labels that show text from the server or a model are always plain text.

A QLabel guesses rich text from what it is given, so a reply like "<b>x</b>" or an image tag could
render as markup. plain_label turns that guess off.
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel


def plain_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label
