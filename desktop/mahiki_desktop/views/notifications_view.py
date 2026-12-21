"""Notifications screen: each family member's alert channel, language and quiet hours. Read only."""
from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..api import NotifyContact
from ..i18n import tr
from ..text import plain_label

CHANNEL_TEXT = {"sms": "SMS", "whatsapp": "WhatsApp"}
LANGUAGE_TEXT = {"en": "English", "hi": "Hindi"}


def contact_line(c: NotifyContact) -> str:
    """One line per person. The phone is shown as its last four digits only."""
    who = c.name or "(no name)"
    if not c.enabled:
        return f"{who}: alerts off."
    phone = f"phone ending {c.phone_tail}" if c.phone_tail else "no phone set"
    quiet = f"{tr('Quiet hours')} {c.quiet_start} to {c.quiet_end}" if c.quiet_start and c.quiet_end else \
        f"{tr('Quiet hours')}: none"
    calls = f"{tr('Calls')}: {tr('On') if c.calls else tr('Off')}"
    if c.calls and c.calls_respect_quiet:
        calls += " (waits for quiet hours)"
    return (f"{who}: {tr('Channel')} {CHANNEL_TEXT.get(c.channel, c.channel)}, {phone}, "
            f"{LANGUAGE_TEXT.get(c.language, c.language)}. {quiet}. {calls}.")


class NotificationsScreen(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("notifications")
        title = plain_label(tr("Notifications"))
        theme.style_title(title)
        self.status = plain_label(tr("Notification settings for each person. Read only: the owner changes these on the server."))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.refresh = QPushButton(tr("Refresh"))
        self.refresh.setAccessibleName("Refresh notification settings")
        self.lines = QListWidget()
        self.lines.setWordWrap(True)
        self.lines.setAccessibleName("Notification settings for each person")
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.refresh)
        col.addWidget(self.status)
        col.addWidget(self.lines, 1)

    def show_contacts(self, contacts: list[NotifyContact]) -> None:
        self.lines.clear()
        for c in contacts:
            self.lines.addItem(QListWidgetItem(contact_line(c)))
        if not contacts:
            self.lines.addItem(QListWidgetItem(tr("No family members set up yet.")))

    def show_error(self, message: str) -> None:
        self.lines.clear()
        self.status.setText(message)
