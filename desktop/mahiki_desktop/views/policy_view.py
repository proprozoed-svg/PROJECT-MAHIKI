"""Policy screen: this account's own rules, in plain words. Read only; the app cannot change them."""
from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..api import Policy
from ..text import plain_label

NONE_TEXT = "No rules are set for your account. Tools run under the server's defaults."
INVALID_TEXT = ("Your rules file is not valid, so the server refuses every tool that changes something "
                "until the owner fixes it.")
UNKNOWN_TEXT = "The server sent a rules state this app does not know. Update the app."
NOTE = "The owner sets these rules on the server. This screen only shows them."


def policy_sentences(p: Policy) -> list[str]:
    if p.state == "ok":
        return list(p.rules) or ["Your rules file is present but lists no rules."]
    if p.state == "none":
        return [NONE_TEXT]
    if p.state == "invalid":
        return [INVALID_TEXT] + ([f"Reason: {p.problem}"] if p.problem else [])
    return [UNKNOWN_TEXT]


class PolicyView(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("policy")
        title = plain_label(tr("Policy"))
        theme.style_title(title)
        self.status = plain_label(tr("Press Refresh to read your rules from the server."))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.refresh = QPushButton(tr("Refresh"))
        self.refresh.setAccessibleName("Refresh rules")
        self.lines = QListWidget()
        self.lines.setWordWrap(True)
        self.lines.setAccessibleName("Your rules")
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.refresh)
        col.addWidget(self.status)
        col.addWidget(self.lines, 1)

    def show_policy(self, policy: Policy) -> None:
        self.lines.clear()
        for text in policy_sentences(policy):
            self.lines.addItem(QListWidgetItem(text))
        self.status.setText(NOTE)

    def show_error(self, message: str) -> None:
        self.lines.clear()
        self.status.setText(message)
