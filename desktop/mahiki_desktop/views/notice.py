"""A plain message bar with an optional command and a Copy button. Used for the server and Ollama states."""
from __future__ import annotations

from ..text import plain_label

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..health import Notice


def copy_report(text: str) -> bool:
    """Copies a multi-line report. Newlines and tabs stay; every other control character is dropped."""
    cleaned = "".join(c for c in text if c in "\n\t" or ord(c) >= 32 and ord(c) != 127)
    if not cleaned.strip():
        return False
    QApplication.clipboard().setText(cleaned)
    return True


def copy_to_clipboard(text: str) -> bool:
    """Copies only text with no control characters, so a pasted line cannot end a command early."""
    if not text or any(ord(c) < 32 or ord(c) == 127 for c in text):
        return False
    QApplication.clipboard().setText(text)
    return True


class NoticeBar(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "card")
        self.setObjectName("notice")
        self.message = plain_label("")
        self.message.setProperty("role", "warn")
        self.message.setWordWrap(True)
        self.command = plain_label("")
        self.command.setProperty("role", "mono")
        self.command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy = QPushButton("Copy command")
        self.copy.setAccessibleName("Copy command")
        self.copy.clicked.connect(self._copy)
        self._text = ""

        row = QHBoxLayout()
        row.addWidget(self.command, 1)
        row.addWidget(self.copy)
        col = QVBoxLayout(self)
        col.addWidget(self.message)
        col.addLayout(row)
        self.hide()

    def show_notice(self, notice: Notice) -> None:
        self.message.setText(notice.message)
        self.command.setText(notice.command)
        self._text = notice.command
        self.command.setVisible(bool(notice.command))
        self.copy.setVisible(bool(notice.command))
        self.copy.setText("Copy command")
        self.show()

    def clear(self) -> None:
        self.hide()

    def _copy(self) -> None:
        self.copy.setText("Copied" if copy_to_clipboard(self._text) else "Not copied")
