"""Tasks screen: create a background task, see its state and log, approve or deny, and cancel.

Every task shows whether it is a dry run. A dry run only logs each step; it calls no tool.
"""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

from ..i18n import tr
from .. import theme
from ..api import ACTIVE_STATES, Task
from ..text import plain_label, reveal

DRY_RUN_TAG = "DRY RUN"
STATE_TEXT = {"queued": "Queued", "running": "Running", "needs_approval": "Needs your approval",
              "done": "Done", "failed": "Failed", "cancelled": "Cancelled"}


def parse_steps(text: str) -> tuple[list[dict[str, Any]], str]:
    """One step per line: `tool` or `tool {"json": "args"}`. Returns (steps, error). Error is '' when fine."""
    steps: list[dict[str, Any]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        tool, _, args_text = line.partition(" ")
        args: Any = {}
        if args_text.strip():
            try:
                args = json.loads(args_text)
            except json.JSONDecodeError:
                return [], f"Line {number}: the arguments after the tool name must be JSON, for example {{\"path\": \"a.txt\"}}."
            if not isinstance(args, dict):
                return [], f"Line {number}: the arguments must be a JSON object, in curly braces."
        steps.append({"tool": tool, "args": args})
    if not steps:
        return [], "Add at least one step, one per line."
    return steps, ""


def parse_grants(text: str) -> list[str]:
    return [g.strip() for g in text.replace(";", ",").split(",") if g.strip()]


def dry_run_output(log) -> list[str]:
    """What a dry run wrote: one line per step, saying what it would run. Empty for a live task."""
    return [line.detail or line.event for line in log if line.event == "dry_run"]


def dry_run_banner(dry_run: bool) -> str:
    if dry_run:
        return "DRY RUN: nothing runs. Each step is only written in the log."
    return "LIVE: steps run the tools you granted. Tools that delete or send still ask you first."


class TasksView(QWidget):
    create_requested = Signal(str, list, list, bool)  # goal, steps, grants, dry_run
    select_requested = Signal(str)
    decide_requested = Signal(str, bool)
    cancel_requested = Signal(str)
    refresh_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._expected = ""  # the task the list has selected: only its reply may fill the pane
        self._shown_id = ""  # the task the pane shows now: Approve and Cancel act on it
        self.setObjectName("tasks")
        self._tasks: dict[str, Task] = {}

        head = plain_label(tr("Background tasks"))
        theme.style_title(head)
        self.kill_note = plain_label(tr(""))
        self.kill_note.setProperty("role", "muted")

        # new task form
        self.goal = QLineEdit()
        self.goal.setPlaceholderText(tr("What should this task do? 1 to 200 characters"))
        self.goal.setAccessibleName("Task goal")
        self.steps = QPlainTextEdit()
        self.steps.setPlaceholderText("One step per line, for example:\nfs.read\nfs.write {\"path\": \"notes.txt\"}")
        self.steps.setAccessibleName("Steps, one per line")
        self.steps.setFixedHeight(96)
        self.grants = QLineEdit()
        self.grants.setPlaceholderText(tr("Tools this task may use, separated by commas, for example fs.read, fs.write"))
        self.grants.setAccessibleName("Granted tools")
        self.dry_run = QCheckBox("Dry run (log each step, run nothing)")
        self.dry_run.setChecked(True)  # the server default is a dry run too
        self.dry_run.setAccessibleName("Dry run")
        self.form_error = plain_label(tr(""))
        self.form_error.setProperty("role", "warn")
        self.form_error.setWordWrap(True)
        self.create_button = QPushButton(tr("Create task"))
        self.create_button.setProperty("role", "primary")
        self.create_button.clicked.connect(self._create)
        form = QFormLayout()
        form.addRow(tr("Goal"), self.goal)
        form.addRow(tr("Steps"), self.steps)
        form.addRow(tr("Grants"), self.grants)
        form.addRow(tr(""), self.dry_run)
        new_box = QWidget()
        nb = QVBoxLayout(new_box)
        nb.setContentsMargins(0, 0, 0, 0)
        nb.addLayout(form)
        nb.addWidget(self.form_error)
        nb.addWidget(self.create_button)

        # task list
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setAccessibleName("Your tasks")
        self.list.currentItemChanged.connect(self._selected)
        refresh = QPushButton(tr("Refresh"))
        refresh.clicked.connect(self.refresh_requested.emit)
        left = QWidget()
        lc = QVBoxLayout(left)
        lc.setContentsMargins(0, 0, 0, 0)
        lc.addWidget(new_box)
        lc.addWidget(plain_label(tr("Your tasks")))
        lc.addWidget(self.list, 1)
        lc.addWidget(refresh)

        # detail
        self.detail_title = plain_label(tr("No task selected"))
        self.detail_title.setWordWrap(True)
        self.banner = plain_label(tr(""))
        self.banner.setWordWrap(True)
        self.banner.setProperty("role", "warn")
        self.state = plain_label(tr(""))
        self.pending = plain_label(tr(""))
        self.pending.setProperty("role", "mono")
        self.pending.setWordWrap(True)
        self.pending.setAccessibleName("Exact action waiting for you")
        self.approve = QPushButton(tr("Approve"))
        self.approve.setProperty("role", "primary")
        self.deny = QPushButton(tr("Deny"))
        self.deny.setProperty("role", "danger")
        self.approve.clicked.connect(lambda: self._decide(True))
        self.deny.clicked.connect(lambda: self._decide(False))
        self.cancel = QPushButton(tr("Cancel task"))
        self.cancel.setProperty("role", "danger")
        self.cancel.clicked.connect(self._cancel)
        actions = QHBoxLayout()
        actions.addWidget(self.approve)
        actions.addWidget(self.deny)
        actions.addStretch(1)
        actions.addWidget(self.cancel)
        self.dry_output = QListWidget()
        self.dry_output.setWordWrap(True)
        self.dry_output.setAccessibleName("Dry-run output")
        self.log = QListWidget()
        self.log.setWordWrap(True)
        self.log.setAccessibleName("Activity log")
        right = QWidget()
        rc = QVBoxLayout(right)
        rc.setContentsMargins(0, 0, 0, 0)
        rc.addWidget(self.detail_title)
        rc.addWidget(self.banner)
        rc.addWidget(self.state)
        rc.addWidget(self.pending)
        rc.addLayout(actions)
        rc.addWidget(plain_label(tr("Dry-run output (what each step would do)")))
        rc.addWidget(self.dry_output, 1)
        rc.addWidget(plain_label(tr("Journal lines for this task")))
        rc.addWidget(self.log, 1)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        col = QVBoxLayout(self)
        col.addWidget(head)
        col.addWidget(self.kill_note)
        col.addWidget(split, 1)
        self._show_detail(None)

    # --- form ---------------------------------------------------------------
    def _create(self) -> None:
        goal = self.goal.text().strip()
        if not goal or len(goal) > 200:
            self.form_error.setText("The goal needs 1 to 200 characters.")
            return
        steps, error = parse_steps(self.steps.toPlainText())
        if error:
            self.form_error.setText(error)
            return
        grants = parse_grants(self.grants.text())
        self.form_error.setText("")
        self.create_requested.emit(goal, steps, grants, self.dry_run.isChecked())

    def clear_form(self) -> None:
        self.goal.clear()
        self.steps.clear()
        self.form_error.setText("")

    def set_kill_on(self, on: bool) -> None:
        self.create_button.setEnabled(not on)
        self.kill_note.setText("Stopped: new tasks cannot start while this is on." if on else "")

    # --- list and detail -------------------------------------------------------
    def show_tasks(self, tasks: list[Task], selected: str = "") -> None:
        self.list.blockSignals(True)
        self.list.clear()
        target = selected or self._expected  # the list keeps the task that was chosen or just created
        self._expected = target
        self._tasks = {t.id: t for t in tasks}
        for task in tasks:
            tag = f"[{DRY_RUN_TAG}] " if task.dry_run else ""
            item = QListWidgetItem(f"{tag}{task.goal}  ·  {STATE_TEXT.get(task.state, task.state)}")
            item.setData(Qt.ItemDataRole.UserRole, task.id)
            self.list.addItem(item)
            if task.id == target:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        if not tasks:
            self._show_detail(None)

    def clear(self) -> None:
        """Forgets every task, for a sign-out."""
        self._expected = self._shown_id = ""
        self.show_tasks([])

    def show_task(self, task: Task) -> None:
        """Fills the pane only with the task that is selected now. A late reply for another task is dropped."""
        if task.id != self._expected:
            return
        self._shown_id = task.id
        self._show_detail(task)

    def expect(self, task_id: str) -> None:
        """Selects a task that was just created, so its reply is the one shown."""
        self._expected = task_id
        self.list.blockSignals(True)
        for row in range(self.list.count()):
            if str(self.list.item(row).data(Qt.ItemDataRole.UserRole)) == task_id:
                self.list.setCurrentRow(row)
        self.list.blockSignals(False)

    def shown_action(self) -> str:
        """The exact action text on the pane, or "" when the pane shows no waiting task."""
        return self._action if self._shown_id else ""

    def shown_id(self) -> str:
        """The task the detail pane shows. Approve and Cancel act on this one, never on the list row."""
        return self._shown_id

    def _selected(self, current, _previous) -> None:
        self._shown_id = ""
        self._action = ""
        if current is None:
            self._expected = ""
            self._show_detail(None)
            return
        task_id = str(current.data(Qt.ItemDataRole.UserRole))
        self._expected = task_id
        self._show_detail(None)  # the pane stays empty until this task's own reply arrives
        self.select_requested.emit(task_id)

    def selected_id(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def _show_detail(self, task: Task | None) -> None:
        if task is None:
            self.detail_title.setText("No task selected. Create one on the left, or pick one in the list.")
            self.banner.setText("")
            self.state.setText("")
            self._action = ""
            self.pending.setText("")
            self.log.clear()
            self.dry_output.clear()
            for button in (self.approve, self.deny, self.cancel):
                button.setEnabled(False)
            return
        self.detail_title.setText(task.goal)
        self.banner.setText(dry_run_banner(task.dry_run))
        grants = ", ".join(task.grants) if task.grants else "none"
        self.state.setText(f"State: {STATE_TEXT.get(task.state, task.state)}.   Granted tools: {grants}")
        waiting = task.state == "needs_approval"
        self._action = task.pending_approval if waiting else ""  # raw: this is what gets hashed
        self.pending.setText(reveal(self._action))
        self.approve.setEnabled(waiting)
        self.deny.setEnabled(waiting)
        self.cancel.setEnabled(task.state in ACTIVE_STATES)
        self.log.clear()
        for line in task.log:
            self.log.addItem(QListWidgetItem(f"{line.time}  {line.event}  {line.detail}".rstrip()))
        self.dry_output.clear()
        dry = dry_run_output(task.log)
        for text in dry or ["No dry-run output for this task."]:
            self.dry_output.addItem(QListWidgetItem(text))

    # --- actions -----------------------------------------------------------------
    def _decide(self, approve: bool) -> None:
        task_id = self._shown_id
        if task_id and task_id == self._expected:
            self.decide_requested.emit(task_id, approve)

    def _cancel(self) -> None:
        task_id = self._shown_id
        if task_id and task_id == self._expected:
            self.cancel_requested.emit(task_id)
