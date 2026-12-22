"""Memory screen: what Mahiki remembers about you. Forget removes one fact at a time."""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label

from .. import theme
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..api import Fact


class MemoryView(QWidget):
    forget_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("memory")
        head = plain_label(tr("What Mahiki remembers about you"))
        head.setProperty("role", "title")
        theme.style_title(head)
        self.hint = plain_label(tr("Select a fact and press Forget to delete it. Mahiki will stop using it."))
        self.hint.setProperty("role", "muted")
        self.list = QListWidget()
        self.list.setAccessibleName("Remembered facts")
        self.forget_btn = QPushButton(tr("Forget selected"))
        self.forget_btn.setProperty("role", "danger")
        self.forget_btn.setEnabled(False)
        self.forget_btn.clicked.connect(self._forget)
        self.list.itemSelectionChanged.connect(lambda: self.forget_btn.setEnabled(bool(self.list.selectedItems())))
        self.status = plain_label(tr(""))
        self.status.setProperty("role", "muted")

        row = QHBoxLayout()
        row.addWidget(self.status, 1)
        row.addWidget(self.forget_btn)
        col = QVBoxLayout(self)
        col.addWidget(head)
        col.addWidget(self.hint)
        col.addWidget(self.list, 1)
        col.addLayout(row)

    def show_facts(self, facts: list[Fact]) -> None:
        self.list.clear()
        for fact in facts:
            item = QListWidgetItem(f"{fact.text}   [{fact.source}]")
            item.setData(Qt.ItemDataRole.UserRole, fact.id)
            self.list.addItem(item)
        self.status.setText(f"{len(facts)} fact(s)" if facts else "Nothing remembered yet.")
        self.forget_btn.setEnabled(False)

    def _forget(self) -> None:
        items = self.list.selectedItems()
        if items:
            self.forget_requested.emit(int(items[0].data(Qt.ItemDataRole.UserRole)))
