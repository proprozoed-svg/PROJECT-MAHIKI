"""Conversations sidebar: list, open, start new, and delete with a confirm. Sits beside the chat."""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..api import Conversation


class ConversationsPanel(QWidget):
    new_requested = Signal()
    open_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("conversations")
        self.setMinimumWidth(200)
        self.setMaximumWidth(260)
        head = plain_label(tr("Chats"))
        head.setProperty("role", "muted")
        self.new_button = QPushButton(tr("New chat"))
        self.new_button.setAccessibleName("Start a new chat")
        self.new_button.clicked.connect(self.new_requested.emit)
        self.list = QListWidget()
        self.list.setAccessibleName("Your chats")
        self.list.setWordWrap(True)  # long titles wrap instead of cutting off
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(self._activated)
        self.list.currentItemChanged.connect(lambda *_: self.delete_button.setEnabled(self.selected_id() != ""))
        self.delete_button = QPushButton(tr("Delete chat"))
        self.delete_button.setProperty("role", "danger")
        self.delete_button.setAccessibleName("Delete the selected chat")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self._delete)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(head)
        col.addWidget(self.new_button)
        col.addWidget(self.list, 1)
        col.addWidget(self.delete_button)

    def show_list(self, items: list[Conversation], current: str = "") -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for conv in items:
            item = QListWidgetItem(conv.title)
            item.setData(Qt.ItemDataRole.UserRole, conv.id)
            self.list.addItem(item)
            if conv.id == current:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.delete_button.setEnabled(self.selected_id() != "")

    def selected_id(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def _activated(self, item: QListWidgetItem) -> None:
        self.open_requested.emit(str(item.data(Qt.ItemDataRole.UserRole)))

    def _delete(self) -> None:
        cid = self.selected_id()
        if cid:
            self.delete_requested.emit(cid)
