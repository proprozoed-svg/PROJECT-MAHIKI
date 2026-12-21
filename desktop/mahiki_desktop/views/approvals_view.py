"""Approvals screen: each tier-3 action shows its exact text. Nothing runs until the user presses Approve."""
from __future__ import annotations

from ..text import plain_label

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..api import Approval


EXPIRED_TEXT = "Denied (no answer). Nothing ran."


class _Card(QFrame):
    """One waiting action. The server denies it when the time runs out; the card shows that too."""

    def __init__(self, approval: Approval, on_decide, on_expired=None) -> None:
        super().__init__()
        self._approval = approval
        self._on_expired = on_expired or (lambda _id: None)
        self._left = approval.expires_in  # None when the server does not say
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.tick)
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
        self._approve, self._deny = approve, deny
        self.countdown = plain_label("")
        self.countdown.setProperty("role", "warn")
        self.countdown.setWordWrap(True)
        self.countdown.setAccessibleName("Time left to answer")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(deny)
        row.addWidget(approve)
        col = QVBoxLayout(self)
        col.addWidget(head)
        col.addWidget(what)
        col.addWidget(exact)
        col.addWidget(consequence)
        col.addWidget(self.countdown)
        col.addLayout(row)
        if self._left is not None and self._left <= 0:
            self._expire()
        elif self._left is not None:
            self._show_left()
            self._timer.start()

    def _show_left(self) -> None:
        minutes, seconds = divmod(self._left, 60)
        self.countdown.setText(f"Answer within {minutes}:{seconds:02d}, or it is denied for no answer.")

    def tick(self) -> None:
        """One second passed. Public so tests can run the clock without waiting."""
        if self._left is None or self._timer is None or not self._timer.isActive():
            return
        self._left -= 1
        if self._left <= 0:
            self._expire()
        else:
            self._show_left()

    def _expire(self) -> None:
        self._timer.stop()
        self._left = 0
        self.countdown.setText(EXPIRED_TEXT)
        self._approve.setEnabled(False)
        self._deny.setEnabled(False)
        self._on_expired(self._approval.id)

    @property
    def expired(self) -> bool:
        return self._left == 0 and not self._timer.isActive()


class ApprovalsView(QWidget):
    decided = Signal(int, bool)
    expired = Signal(int)  # the card ran out of time: denied for no answer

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
            self._cards.insertWidget(self._cards.count() - 1,
                                     _Card(approval, self.decided.emit, self.expired.emit))
        self.status.setText(f"{len(approvals)} action(s) waiting for you." if approvals
                            else "Nothing waiting for you.")
