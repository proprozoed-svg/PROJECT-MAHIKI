"""Approvals screen: each tier-3 action shows its exact text. Nothing runs until the user presses Approve."""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label, reveal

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
        head = plain_label(f"Approval needed  ·  tier {approval.tier}  ·  tool {reveal(approval.tool)}")
        head.setProperty("role", "warn")
        head.setWordWrap(True)
        what = plain_label(tr("Exact action. This is the only thing that will run:"))
        what.setProperty("role", "muted")
        what.setWordWrap(True)
        exact = plain_label(reveal(approval.action))
        exact.setProperty("role", "mono")
        exact.setWordWrap(True)
        exact.setAccessibleName("Exact action")
        consequence = plain_label(tr("Approve runs this one action once. Deny stops it, and nothing runs."))
        consequence.setProperty("role", "muted")
        consequence.setWordWrap(True)
        approve = QPushButton(tr("Approve"))
        approve.setProperty("role", "primary")
        approve.setAccessibleName(f"Approve: {reveal(approval.action)}")
        deny = QPushButton(tr("Deny"))
        deny.setProperty("role", "danger")
        deny.setAccessibleName(f"Deny: {reveal(approval.action)}")
        approve.clicked.connect(lambda: on_decide(approval.id, True))
        deny.clicked.connect(lambda: on_decide(approval.id, False))
        self._approve, self._deny = approve, deny
        self.countdown = plain_label(tr(""))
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
    def approval(self) -> Approval:
        return self._approval

    @property
    def expired(self) -> bool:
        return self._left == 0 and not self._timer.isActive()


class ApprovalsView(QWidget):
    decided = Signal(int, bool)
    expired = Signal(int)  # the card ran out of time: denied for no answer

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("approvals")
        self.status = plain_label(tr("Nothing waiting for you."))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self._holder = QWidget()
        self._cards = QVBoxLayout(self._holder)
        self._cards.addStretch(1)
        self._by_id: dict[int, _Card] = {}  # one card per approval id, kept while the approval is still waiting
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._holder)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        col = QVBoxLayout(self)
        col.addWidget(self.status)
        col.addWidget(scroll, 1)

    def show_pending(self, approvals: list[Approval]) -> None:
        """Updates the cards in place. A card that is still waiting stays where it is, so the poll never
        moves the card under the pointer or drops keyboard focus. Only new and gone approvals change."""
        wanted = {a.id: a for a in approvals}
        for approval_id, card in list(self._by_id.items()):
            shown = card.approval
            if approval_id not in wanted or wanted[approval_id].action != shown.action:
                self._drop(card)  # gone, or the action behind this id changed: the card is not trusted any more
        for approval in approvals:
            if approval.id not in self._by_id:
                card = _Card(approval, self.decided.emit, self.expired.emit)
                self._by_id[approval.id] = card
                self._cards.insertWidget(self._cards.count() - 1, card)
        self.status.setText(f"{len(approvals)} action(s) waiting for you." if approvals
                            else "Nothing waiting for you.")

    def shown_action(self, approval_id: int) -> str | None:
        """The exact action text on the card for this id, or None if no card shows it."""
        card = self._by_id.get(approval_id)
        return card.approval.action if card is not None else None

    def _drop(self, card: _Card) -> None:
        for approval_id, held in list(self._by_id.items()):
            if held is card:
                del self._by_id[approval_id]
        self._cards.removeWidget(card)
        card.hide()
        card.setParent(None)  # leaves the layout at once; deleteLater runs later
        card.deleteLater()
