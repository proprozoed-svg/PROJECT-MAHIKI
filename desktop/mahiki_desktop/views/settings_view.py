"""Settings: the server address and the local model names. Saved on this computer only."""
from __future__ import annotations

from ..text import plain_label

from .. import theme
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from ..api import Settings
from ..i18n import LANGUAGES, TEXT_SIZES, tr
from ..urls import check_url


class SettingsView(QWidget):
    saved = Signal(object)
    test_requested = Signal()
    report_requested = Signal()
    rules_saved = Signal(str)
    sign_out = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("settings")
        head = plain_label("Settings")
        head.setProperty("role", "title")
        theme.style_title(head)
        self.user = plain_label("")
        self.server = QLineEdit()
        self.ollama = QLineEdit()
        self.ollama.setAccessibleName("Ollama address")
        self.speech_engine = QComboBox()
        self.speech_engine.addItem("Off (no speech engine)", "none")
        self.speech_engine.addItem("faster-whisper, if installed", "faster-whisper")
        self.speech_engine.setAccessibleName("Speech engine")
        self.show_companion = QCheckBox("Show the Mahiki companion on the Chat screen")
        self.show_companion.setAccessibleName("Show the Mahiki companion")
        self.global_hotkey = QCheckBox("Stop all my tasks with Ctrl+Shift+K from any window (optional)")
        self.global_hotkey.setAccessibleName("Stop all my tasks from any window")
        self.language = QComboBox()
        self.language.setAccessibleName("Language")
        for code, name in LANGUAGES:
            self.language.addItem(name, code)
        self.text_size = QComboBox()
        self.text_size.setAccessibleName("Text size")
        for key, name, _scale in TEXT_SIZES:
            self.text_size.addItem(name, key)
        self.hotkey_note = plain_label("")
        self.hotkey_note.setProperty("role", "muted")
        self.hotkey_note.setWordWrap(True)
        self.hotkey_note.setAccessibleName("Hotkey status")
        self.fatigue = plain_label("")
        self.fatigue.setProperty("role", "muted")
        self.fatigue.setWordWrap(True)
        self.fatigue.setAccessibleName("Approvals today")
        self.speech_model = QLineEdit()
        self.speech_model.setAccessibleName("Speech model")
        self.speech_model.setPlaceholderText("base, small or medium")
        self.route = QComboBox()
        self.route.addItems(["This computer (default port)", "Another address"])
        self.route.setAccessibleName("Local model route")
        self.route.currentIndexChanged.connect(self._route_changed)
        self.test_button = QPushButton("Test connection")
        self.test_button.setAccessibleName("Test connection")
        self.test_button.clicked.connect(lambda _=False: self.test_requested.emit())
        self.report = QPushButton("Report a problem")
        self.report.setAccessibleName("Report a problem")
        self.report.clicked.connect(lambda _=False: self.report_requested.emit())
        self.report_result = plain_label("")
        self.report_result.setProperty("role", "muted")
        self.report_result.setWordWrap(True)
        self.test_result = plain_label("")
        self.test_result.setProperty("role", "muted")
        self.test_result.setWordWrap(True)
        self.chat_model = QLineEdit()
        self.code_model = QLineEdit()
        self.small_model = QLineEdit()
        for widget, name in ((self.server, "Server address"), (self.chat_model, "Chat model"),
                             (self.code_model, "Code model"), (self.small_model, "Small model")):
            widget.setAccessibleName(name)
        form = QFormLayout()
        form.addRow("Signed in as", self.user)
        form.addRow("Server address", self.server)
        form.addRow("Local model route", self.route)
        form.addRow("Speech engine", self.speech_engine)
        form.addRow("Speech model", self.speech_model)
        form.addRow("Companion", self.show_companion)
        form.addRow("Ollama address", self.ollama)
        form.addRow("Chat model", self.chat_model)
        form.addRow("Code model", self.code_model)
        form.addRow("Small model", self.small_model)
        form.addRow("Hotkey", self.global_hotkey)
        form.addRow(tr("Language"), self.language)
        form.addRow(tr("Text size"), self.text_size)
        form.addRow("", self.hotkey_note)
        form.addRow("Approvals today", self.fatigue)
        self.rules = QPlainTextEdit()
        self.rules.setPlaceholderText("Rules for Mahiki, for example: Answer in short bullets. Up to 200 lines.")
        self.rules.setAccessibleName("Rules")
        self.rules.setFixedHeight(120)
        self.rules_save = QPushButton("Save rules")
        self.rules_save.clicked.connect(lambda: self.rules_saved.emit(self.rules.toPlainText()))
        self.error = plain_label("")
        self.error.setProperty("role", "warn")
        self.error.setWordWrap(True)
        self.warning = plain_label("")
        self.warning.setProperty("role", "warn")
        self.warning.setWordWrap(True)
        save = QPushButton("Save")
        save.setProperty("role", "primary")
        save.clicked.connect(self._save)
        out = QPushButton("Sign out")
        out.setProperty("role", "danger")
        out.clicked.connect(self.sign_out.emit)
        self.rules_save.setAccessibleName("Save rules")
        row = QHBoxLayout()
        row.addWidget(out)
        row.addStretch(1)
        row.addWidget(save)
        body = QWidget()
        col = QVBoxLayout(body)
        col.addWidget(head)
        col.addLayout(form)
        rules_head = plain_label("Rules (read first in every answer, on the server)")
        rules_head.setProperty("role", "muted")
        col.addWidget(rules_head)
        col.addWidget(self.rules)
        rules_row = QHBoxLayout()
        rules_row.addStretch(1)
        rules_row.addWidget(self.rules_save)
        col.addLayout(rules_row)
        test_row = QHBoxLayout()
        test_row.addStretch(1)
        test_row.addWidget(self.test_button)
        col.addLayout(test_row)
        col.addWidget(self.test_result)
        report_row = QHBoxLayout()
        report_row.addStretch(1)
        report_row.addWidget(self.report)
        col.addLayout(report_row)
        col.addWidget(self.report_result)
        col.addWidget(self.warning)
        col.addWidget(self.error)
        col.addStretch(1)
        col.addLayout(row)
        scroll = QScrollArea()  # a long form still fits a short window, at any font size
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        # Keyboard order: rules, then Save, then Sign out. Set after the widgets are in the window.
        self.setTabOrder(self.rules_save, save)
        self.setTabOrder(save, out)
        self._current: Settings | None = None

    def load(self, s: Settings) -> None:
        self._current = s
        self.user.setText(s.user_name or "(nobody)")
        self.server.setText(s.server_url)
        index = self.speech_engine.findData(s.speech_engine)
        self.speech_engine.setCurrentIndex(max(index, 0))
        self.speech_model.setText(s.speech_model)
        self.show_companion.setChecked(s.show_companion)
        self.global_hotkey.setChecked(s.global_hotkey)
        self.language.setCurrentIndex(max(self.language.findData(s.language), 0))
        self.text_size.setCurrentIndex(max(self.text_size.findData(s.text_size), 0))
        self.route.blockSignals(True)  # set the route first, so it does not overwrite the saved address
        self.route.setCurrentIndex(0 if s.ollama_url == Settings().ollama_url else 1)
        self.route.blockSignals(False)
        self.ollama.setEnabled(self.route.currentIndex() == 1)
        self.ollama.setText(s.ollama_url)
        self.test_result.setText("")
        self.chat_model.setText(s.chat_model)
        self.code_model.setText(s.code_model)
        self.small_model.setText(s.small_model)
        self.error.setText("")

    def _route_changed(self, index: int) -> None:
        local = index == 0
        if local:
            self.ollama.setText(Settings().ollama_url)
        self.ollama.setEnabled(not local)

    def connection_inputs(self) -> tuple[str, str, dict[str, str]]:
        """The addresses and model names as typed now, not as saved."""
        return (self.server.text().strip(), self.ollama.text().strip(),
                {"chat": self.chat_model.text().strip(), "code": self.code_model.text().strip(),
                 "small": self.small_model.text().strip()})

    def show_hotkey_note(self, text: str) -> None:
        self.hotkey_note.setText(text)

    def show_fatigue(self, lines: list[str]) -> None:
        self.fatigue.setText("\n".join(lines))

    def show_report_result(self, text: str) -> None:
        self.report_result.setText(text)

    def show_test_result(self, text: str) -> None:
        self.test_result.setText(text)

    def show_rules(self, text: str) -> None:
        self.rules.setPlainText(text)

    def show_error(self, message: str) -> None:
        self.error.setText(message)

    def _save(self) -> None:
        url = self.server.text().strip()
        server_check = check_url(url)
        if not server_check.ok:
            self.error.setText(server_check.message)
            return
        ollama = self.ollama.text().strip()
        ollama_check = check_url(ollama)
        if not ollama_check.ok:
            self.error.setText(f"Ollama address: {ollama_check.message}")
            return
        self.warning.setText(server_check.message)  # empty for this computer; a clear warning for a remote host
        models = [self.chat_model.text().strip(), self.code_model.text().strip(), self.small_model.text().strip()]
        if not all(models):
            self.error.setText("Each model needs a name, for example qwen3.5:9b.")
            return
        base = self._current or Settings()
        new = Settings(server_url=url, ollama_url=ollama, chat_model=models[0], code_model=models[1],
                       small_model=models[2],
                       user_name=base.user_name,
                       speech_engine=str(self.speech_engine.currentData() or "none"),
                       speech_model=self.speech_model.text().strip() or "base",
                       show_companion=self.show_companion.isChecked(),
                       global_hotkey=self.global_hotkey.isChecked(),
                       language=str(self.language.currentData() or "en"),
                       text_size=str(self.text_size.currentData() or "normal"), extra=dict(base.extra))
        self.error.setText("")
        self._current = new
        self.saved.emit(new)
