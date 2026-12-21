"""Chat screen: transcript, input box, send. Enter sends, Shift+Enter adds a new line."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from .companion import CompanionWidget

from ..i18n import tr
from ..api import ChatLine
from ..theme import ACCENT, MUTED, OK
from .conversations_view import ConversationsPanel


class _Input(QPlainTextEdit):
    send_requested = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt name)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            return
        super().keyPressEvent(event)


class ChatView(QWidget):
    send = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("chat")
        self.transcript = QTextBrowser()
        self.transcript.setOpenExternalLinks(False)
        self.transcript.setAccessibleName("Conversation")
        self.input = _Input()
        self.input.setPlaceholderText(tr("Ask Mahiki something. Enter sends, Shift+Enter adds a line."))
        self.input.setAccessibleName("Message")
        self.input.setFixedHeight(self.input.fontMetrics().lineSpacing() * 3 + 20)  # three lines, any font
        self.input.send_requested.connect(self._submit)
        self.button = QPushButton(tr("Send"))
        self.button.setProperty("role", "primary")
        self.button.clicked.connect(self._submit)

        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignBottom)

        self.panel = ConversationsPanel()
        right = QWidget()
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        self.companion = CompanionWidget()  # the Mahiki companion, at the top of the Chat screen
        col.addWidget(self.companion, 0, Qt.AlignmentFlag.AlignLeft)
        col.addWidget(self.transcript, 1)
        col.addLayout(row)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.panel)
        outer.addWidget(right, 1)
        self.busy = False

    def _submit(self) -> None:
        text = self.input.toPlainText().strip()
        if not text or self.busy:
            return
        self.input.clear()
        self.add_message("You", text)
        self.send.emit(text)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.button.setEnabled(not busy)
        self.button.setText("Working..." if busy else "Send")

    def clear_transcript(self) -> None:
        self.transcript.clear()

    def show_lines(self, lines: list[ChatLine]) -> None:
        self.clear_transcript()
        for line in lines:
            who = "You" if line.role == "You" else (line.role.capitalize() or "Mahiki")
            self.add_message(who, line.text)

    def add_message(self, who: str, text: str, detail: str = "") -> None:
        color = ACCENT if who == "You" else OK
        body = escape(text).replace("\n", "<br>")
        extra = f"<div style='color:{MUTED};font-size:13px;margin-top:4px'>{escape(detail)}</div>" if detail else ""
        self.transcript.append(
            f"<p><b style='color:{color}'>{escape(who)}</b><br>{body}{extra}</p>"
        )
