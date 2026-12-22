"""Plan screen: the tracked steps for the latest task. Status is shown with text and a symbol, not only color."""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label

from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ..api import PlanStep

SYMBOL = {"pending": "○", "running": "▶", "done": "✓", "failed": "✕", "skipped": "–"}


class PlanView(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("plan")
        self.heading = plain_label(tr("No task yet. Send a message in Chat and its steps show here."))
        self.heading.setProperty("role", "muted")
        self.heading.setWordWrap(True)
        self.list = QListWidget()
        self.list.setAccessibleName("Plan steps")
        col = QVBoxLayout(self)
        col.addWidget(self.heading)
        col.addWidget(self.list, 1)

    def show_steps(self, steps: list[PlanStep], task_id: str = "") -> None:
        self.list.clear()
        for step in steps:
            item = QListWidgetItem(f"{SYMBOL.get(step.status, '○')}  {step.text}  ({step.status})")
            self.list.addItem(item)
        done = sum(1 for s in steps if s.status == "done")
        self.heading.setText(f"Task {task_id[:8]}: {done} of {len(steps)} steps done" if steps
                             else "No steps for this task.")
