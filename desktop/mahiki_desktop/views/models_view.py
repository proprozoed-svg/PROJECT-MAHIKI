"""Models screen: each configured model, whether Ollama has it, and the command to download it.

Built as a grid of plain rows (not a table) so each row can hold its own Copy button.
"""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label

from .. import theme
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from ..health import ROLE_LABELS, ModelRow
from .notice import copy_to_clipboard

STATUS_TEXT = {"installed": "Installed", "missing": "Missing", "unknown": "Unknown"}
STATUS_ROLE = {"installed": "ok", "missing": "warn", "unknown": "muted"}


class ModelsView(QWidget):
    refresh_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("models")
        head = plain_label(tr("Models"))
        head.setProperty("role", "title")
        theme.style_title(head)
        self.summary = plain_label(tr("Checking..."))
        self.summary.setProperty("role", "muted")
        self.summary.setWordWrap(True)
        refresh = QPushButton(tr("Check again"))
        refresh.clicked.connect(self.refresh_requested.emit)
        top = QHBoxLayout()
        top.addWidget(self.summary, 1)
        top.addWidget(refresh)

        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setColumnStretch(3, 1)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(8)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self._grid_host)
        scroll.setAccessibleName("Configured models")

        col = QVBoxLayout(self)
        col.addWidget(head)
        col.addLayout(top)
        col.addWidget(scroll, 1)

    def show_state(self, server_ok: bool, ollama_running: bool, rows: list[ModelRow]) -> None:
        def word(ok: bool) -> str:
            return "running" if ok else "not running"
        self.summary.setText(f"Mahiki server: {word(server_ok)}.   Ollama: {word(ollama_running)}.")
        self._clear_grid()
        for col, title in enumerate(("Role", "Model", "Status", "Download")):
            label = plain_label(title)
            label.setProperty("role", "muted")
            self._grid.addWidget(label, 0, col)
        for r, row in enumerate(rows, start=1):
            self._grid.addWidget(plain_label(ROLE_LABELS.get(row.role, row.role)), r, 0)
            name = plain_label(row.name)
            name.setProperty("role", "mono")
            self._grid.addWidget(name, r, 1)
            status = plain_label(STATUS_TEXT.get(row.status, row.status))
            status.setProperty("role", STATUS_ROLE.get(row.status, "muted"))
            self._grid.addWidget(status, r, 2)
            self._grid.addWidget(self._download_cell(row), r, 3)

    def _download_cell(self, row: ModelRow) -> QWidget:
        if not row.command:
            hint = "Start Ollama to check" if row.status == "unknown" else "Nothing to download"
            return plain_label(hint)
        cell = QWidget()
        line = QHBoxLayout(cell)
        line.setContentsMargins(0, 0, 0, 0)
        cmd = plain_label(row.command)
        cmd.setProperty("role", "mono")
        cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy = QPushButton(tr("Copy command"))
        copy.setAccessibleName(f"Copy command for {row.name}")
        copy.clicked.connect(lambda _=False, text=row.command: copy_to_clipboard(text))
        line.addWidget(cmd, 1)
        line.addWidget(copy)
        return cell

    def _clear_grid(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
