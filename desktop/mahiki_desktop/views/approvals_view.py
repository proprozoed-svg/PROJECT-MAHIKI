"""Approvals screen: each tier-3 action shows its exact text. Nothing runs until the user presses Approve."""
from __future__ import annotations

from ..text import plain_label

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..api import Approval


class _Card(QFrame):
    def __init__(self, approval: Approval, on_decide) -> None:
        super().__init__()
        self.setProperty("role", "card")
        head = plain_label(f"Approval needed  ·  tier {approval.tier}  ·  tool {approval.tool}")
        head.setProperty("role", "warn")
        head.setWordWrap(True)
        what = plain_label("Exact action. This is the only thing that will run:")
        what.setProperty("role", "muted")
        what.setWordWrap(True)
        exact = plain_label(approval.action)
        exact.setProperty("role", "mono")
        exact.setWordWrap(True)
        exact.setAccessibleName("Exact action")
        consequence = plain_label("Approve runs this one action once. Deny stops it, and nothing runs.")
        consequence.setProperty("role", "muted")
        consequence.setWordWrap(True)
        approve = QPushButton("Approve")
        approve.setProperty("role", "primary")
        approve.setAccessibleName(f"Approve: {approval.action}")
        deny = QPushButton("Deny")
        deny.setProperty("role", "danger")
        deny.setAccessibleName(f"Deny: {approval.action}")
        approve.clicked.connect(lambda: on_decide(approval.id, True))
        deny.clicked.connect(lambda: on_decide(approval.id, False))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(deny)
        row.addWidget(approve)
        col = QVBoxLayout(self)
        col.addWidget(head)
        col.addWidget(what)
        col.addWidget(exact)
        col.addWidget(consequence)
        col.addLayout(row)


class ApprovalsView(QWidget):
    decided = Signal(int, bool)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("approvals")
        self.status = plain_label("Nothing waiting for you.")
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self._holder = QWidget()
        self._cards = QVBoxLayout(self._holder)
        self._cards.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._holder)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        col = QVBoxLayout(self)
        col.addWidget(self.status)
        col.addWidget(scroll, 1)

    def show_pending(self, approvals: list[Approval]) -> None:
        while self._cards.count() > 1:
            widget = self._cards.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)  # leaves the layout at once; deleteLater runs later
                widget.deleteLater()
        for approval in approvals:
            self._cards.insertWidget(self._cards.count() - 1, _Card(approval, self.decided.emit))
        self.status.setText(f"{len(approvals)} action(s) waiting for you." if approvals
                            else "Nothing waiting for you.")
