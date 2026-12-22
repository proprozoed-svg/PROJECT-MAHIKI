"""Audit screen: the server's audit summary in plain language. Read only; it changes nothing."""
from __future__ import annotations

from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..api import AuditSummary
from ..text import plain_label


def _times(n: int) -> str:
    return f"{n} time" if n == 1 else f"{n} times"


def audit_sentences(s: AuditSummary) -> list[str]:
    lines = []
    lines.append("Tools used: " + ", ".join(f"{t} ({_times(n)})" for t, n in s.tools) + "."
                 if s.tools else "No tools were used.")
    if s.approvals:
        parts = [f"{s.approvals[k]} {label}" for k, label in
                 (("asked", "asked"), ("approved", "approved"), ("denied", "denied")) if k in s.approvals]
        lines.append("Approvals: " + ", ".join(parts) + ".")
    else:
        lines.append("Approvals: not reported by the server.")
    lines.append(f"Denials: {s.denials}." if s.denials is not None else "Denials: not reported by the server.")
    if s.safe_mode is True:
        lines.append("Safe mode: ON. Only read tools run, and background tasks wait.")
    elif s.safe_mode is False:
        lines.append("Safe mode: off.")
    lines.append("Outside hosts contacted: " + ", ".join(s.egress_hosts) + "." if s.egress_hosts
                 else "No outside hosts were contacted.")
    lines.append(f"Calls refused by a limit: {s.limit_refusals}." if s.limit_refusals is not None
                 else "Calls refused by a limit: not reported by the server.")
    if s.chain_ok is True:
        lines.append("Audit log check: intact. No line has been changed, reordered or removed.")
    elif s.chain_ok is False:
        lines.append("Audit log check: FAILED. A line may have been changed, reordered or removed.")
    else:
        lines.append("Audit log check: not reported by the server.")
    return lines


class AuditView(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("audit")
        title = plain_label(tr("Audit"))
        theme.style_title(title)
        self.status = plain_label(tr("Press Refresh to read the audit summary from the server."))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.refresh = QPushButton(tr("Refresh"))
        self.refresh.setAccessibleName("Refresh audit summary")
        self.lines = QListWidget()
        self.lines.setWordWrap(True)
        self.lines.setAccessibleName("Audit summary")
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.refresh)
        col.addWidget(self.status)
        col.addWidget(self.lines, 1)

    def show_summary(self, summary: AuditSummary) -> None:
        self.lines.clear()
        for text in audit_sentences(summary):
            self.lines.addItem(QListWidgetItem(text))
        self.status.setText("Summary from the server.")

    def show_error(self, message: str) -> None:
        self.lines.clear()
        self.status.setText(message)
