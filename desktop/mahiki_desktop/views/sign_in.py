"""First screen: the user signs in by name. Every user gets their own name in Mahiki."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

NAME_MAX = 40


class SignInView(QWidget):
    signed_in = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("signIn")
        title = QLabel("Sign in to Mahiki")
        title.setProperty("role", "title")
        hint = QLabel("Type the name you want Mahiki to use for you. Up to 40 letters or numbers.")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)

        self.name = QLineEdit()
        self.name.setPlaceholderText("Your name")
        self.name.setAccessibleName("Your name")
        self.name.setMaxLength(NAME_MAX)
        self.error = QLabel("")
        self.error.setProperty("role", "warn")

        self.button = QPushButton("Continue")
        self.button.setProperty("role", "primary")
        self.button.setDefault(True)
        self.button.clicked.connect(self._submit)
        self.name.returnPressed.connect(self._submit)

        row = QHBoxLayout()
        row.addWidget(self.name, 1)
        row.addWidget(self.button)

        card = QWidget()
        card.setMaximumWidth(520)
        col = QVBoxLayout(card)
        col.addWidget(title)
        col.addWidget(hint)
        col.addLayout(row)
        col.addWidget(self.error)

        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addWidget(card, 0)
        outer.addStretch(1)
        self.name.setFocus()

    def _submit(self) -> None:
        name = self.name.text().strip()
        if not name:
            self.error.setText("Please type a name first.")
            return
        if not all(ch.isalnum() or ch in " ._-" for ch in name):
            self.error.setText("Use letters, numbers, spaces, dots, dashes or underscores.")
            return
        self.error.setText("")
        self.signed_in.emit(name)
