"""Settings: the server address and the local model names. Saved on this computer only."""
from __future__ import annotations

from .. import theme
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from ..api import Settings


class SettingsView(QWidget):
    saved = Signal(object)
    rules_saved = Signal(str)
    sign_out = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("settings")
        head = QLabel("Settings")
        head.setProperty("role", "title")
        theme.style_title(head)
        self.user = QLabel("")
        self.server = QLineEdit()
        self.ollama = QLineEdit()
        self.ollama.setAccessibleName("Ollama address")
        self.chat_model = QLineEdit()
        self.code_model = QLineEdit()
        self.small_model = QLineEdit()
        for widget, name in ((self.server, "Server address"), (self.chat_model, "Chat model"),
                             (self.code_model, "Code model"), (self.small_model, "Small model")):
            widget.setAccessibleName(name)
        form = QFormLayout()
        form.addRow("Signed in as", self.user)
        form.addRow("Server address", self.server)
        form.addRow("Ollama address", self.ollama)
        form.addRow("Chat model", self.chat_model)
        form.addRow("Code model", self.code_model)
        form.addRow("Small model", self.small_model)
        self.rules = QPlainTextEdit()
        self.rules.setPlaceholderText("Rules for Mahiki, for example: Answer in short bullets. Up to 200 lines.")
        self.rules.setAccessibleName("Rules")
        self.rules.setFixedHeight(120)
        self.rules_save = QPushButton("Save rules")
        self.rules_save.clicked.connect(lambda: self.rules_saved.emit(self.rules.toPlainText()))
        self.error = QLabel("")
        self.error.setProperty("role", "warn")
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
        rules_head = QLabel("Rules (read first in every answer, on the server)")
        rules_head.setProperty("role", "muted")
        col.addWidget(rules_head)
        col.addWidget(self.rules)
        rules_row = QHBoxLayout()
        rules_row.addStretch(1)
        rules_row.addWidget(self.rules_save)
        col.addLayout(rules_row)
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
        self.ollama.setText(s.ollama_url)
        self.chat_model.setText(s.chat_model)
        self.code_model.setText(s.code_model)
        self.small_model.setText(s.small_model)
        self.error.setText("")

    def show_rules(self, text: str) -> None:
        self.rules.setPlainText(text)

    def show_error(self, message: str) -> None:
        self.error.setText(message)

    def _save(self) -> None:
        url = self.server.text().strip()
        if not url.startswith(("http://127.0.0.1", "http://localhost")) and not url.startswith("https://"):
            self.error.setText("Use https://, or http:// for 127.0.0.1 or localhost.")
            return
        ollama = self.ollama.text().strip()
        if not ollama.startswith(("http://", "https://")):
            self.error.setText("The Ollama address must start with http:// or https://, for example http://localhost:11434.")
            return
        models = [self.chat_model.text().strip(), self.code_model.text().strip(), self.small_model.text().strip()]
        if not all(models):
            self.error.setText("Each model needs a name, for example qwen3.5:9b.")
            return
        base = self._current or Settings()
        new = Settings(server_url=url, ollama_url=ollama, chat_model=models[0], code_model=models[1],
                       small_model=models[2],
                       user_name=base.user_name, extra=dict(base.extra))
        self.error.setText("")
        self._current = new
        self.saved.emit(new)
