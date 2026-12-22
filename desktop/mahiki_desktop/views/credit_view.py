"""Credit screen: balance, holds and history from the server's read-only credit route. It changes nothing.
Top-ups, rules and payment confirmations are owner command-line jobs on the server, not buttons here."""
from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..api import CreditView
from ..text import plain_label

READ_ONLY = "Read only. Top-ups, limits and payment confirmations are done by the owner on the server."


def rupees(paise: int) -> str:
    """Paise to text: 45000 -> "₹450.00". Negative values keep their sign."""
    sign = "-" if paise < 0 else ""
    whole, part = divmod(abs(paise), 100)
    return f"{sign}₹{whole}.{part:02d}"


def credit_sentences(view: CreditView) -> list[str]:
    lines = [f"Balance you can spend now: {rupees(view.balance_paise)}.",
             f"Held for orders in progress: {rupees(view.holds_paise)}."]
    if view.low:
        lines.append("Low balance: under the line the owner set.")
    if view.frozen:
        lines.append("Spending is FROZEN: a balance check failed. The owner must review it first.")
    if view.invariant_ok is True:
        lines.append("Balance check: matches the ledger.")
    elif view.invariant_ok is False:
        lines.append("Balance check: FAILED. The ledger and the balance disagree.")
    else:
        lines.append("Balance check: not reported by the server.")
    if view.chain_ok is False:
        lines.append("History check: FAILED. A history line may have been changed.")
    if view.stuck:
        lines.append(f"Payments waiting too long for an answer: {view.stuck}.")
    for p in view.payments:
        cost = f", cost {rupees(p.cost_paise)}" if p.cost_paise is not None else ""
        lines.append(f"Payment {p.id}: {p.kind} by {p.method}, {rupees(p.amount_paise)}{cost}, {p.state}.")
    for e in view.entries:
        note = f" ({e.note})" if e.note else ""
        lines.append(f"{e.ts}  {e.kind}  {rupees(e.amount_paise)}{note}")
    if not view.entries and not view.payments:
        lines.append("No credit history yet.")
    return lines


class CreditScreen(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("credit")
        title = plain_label(tr("Credit"))
        theme.style_title(title)
        self.status = plain_label(tr("Press Refresh to read your credit from the server."))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.refresh = QPushButton(tr("Refresh"))
        self.refresh.setAccessibleName("Refresh credit")
        self.lines = QListWidget()
        self.lines.setWordWrap(True)
        self.lines.setAccessibleName("Credit balance and history")
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.refresh)
        col.addWidget(self.status)
        col.addWidget(self.lines, 1)

    def show_credit(self, view: CreditView) -> None:
        self.lines.clear()
        for text in credit_sentences(view):
            self.lines.addItem(QListWidgetItem(text))
        self.status.setText(READ_ONLY)

    def show_error(self, message: str) -> None:
        self.lines.clear()
        self.status.setText(message)
