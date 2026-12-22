"""First screen: the user signs in by name. Every user gets their own name in Mahiki."""
from __future__ import annotations

from ..i18n import tr
from ..text import plain_label

from .. import theme
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

NAME_MAX = 40


class SignInView(QWidget):
    signed_in = Signal(str, str)  # name, key. The key is passed on once and never saved.

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("signIn")
        title = plain_label(tr("Sign in to Mahiki"))
        title.setProperty("role", "title")
        theme.style_title(title)
        hint = plain_label(tr("Type your name and the key your admin gave you when your account was made."))
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)

        self.name = QLineEdit()
        self.name.setPlaceholderText(tr("Your name"))
        self.name.setAccessibleName("Your name")
        self.name.setMaxLength(NAME_MAX)
        self.key = QLineEdit()
        self.key.setPlaceholderText(tr("Key"))
        self.key.setAccessibleName("Key")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)  # hidden on screen
        self.key.setMaxLength(256)
        self.device = QLineEdit()  # this computer's key, from the owner: mahiki device add
        self.device.setPlaceholderText(tr("Device key (dk_...)"))
        self.device.setAccessibleName("Device key for this computer")
        self.device.setEchoMode(QLineEdit.EchoMode.Password)  # hidden on screen
        self.device.setMaxLength(256)
        self.passphrase = QLineEdit()  # one value for the whole server, only when the owner turned it on
        self.passphrase.setPlaceholderText(tr("Leave empty if the owner set none"))
        self.passphrase.setAccessibleName("Server passphrase")
        self.passphrase.setEchoMode(QLineEdit.EchoMode.Password)
        self.passphrase.setMaxLength(512)
        self.error = plain_label(tr(""))
        self.error.setProperty("role", "warn")
        self.error.setWordWrap(True)

        self.button = QPushButton(tr("Continue"))
        self.button.setProperty("role", "primary")
        self.button.setDefault(True)
        self.button.clicked.connect(self._submit)
        self.name.returnPressed.connect(self.key.setFocus)
        self.key.returnPressed.connect(self._submit)

        card = QWidget()
        card.setMaximumWidth(420)
        col = QVBoxLayout(card)
        col.setSpacing(10)
        col.addWidget(title)
        col.addWidget(hint)
        name_label = plain_label(tr("Name"))
        key_label = plain_label(tr("Key"))
        name_label.setBuddy(self.name)
        key_label.setBuddy(self.key)
        col.addWidget(name_label)
        col.addWidget(self.name)
        col.addWidget(key_label)
        col.addWidget(self.key)
        device_label = plain_label(tr("Device key for this computer"))
        device_label.setBuddy(self.device)
        col.addWidget(device_label)
        col.addWidget(self.device)
        passphrase_label = plain_label(tr("Server passphrase"))
        passphrase_label.setBuddy(self.passphrase)
        col.addWidget(passphrase_label)
        col.addWidget(self.passphrase)
        col.addWidget(self.error)
        col.addWidget(self.button)

        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addWidget(card, 0)
        outer.addStretch(1)
        self.name.setFocus()

    def prefill(self, name: str) -> None:
        self.name.setText(name)
        self.key.clear()
        self.error.setText("")
        (self.key if name else self.name).setFocus()

    def show_server_down(self, command: str) -> None:
        self.show_error(f"The Mahiki server is not running. In a terminal, run: {command}")

    def show_error(self, message: str) -> None:
        self.error.setText(message)
        self.key.clear()

    def set_busy(self, busy: bool) -> None:
        self.button.setEnabled(not busy)
        self.button.setText("Signing in..." if busy else "Continue")
        self.name.setEnabled(not busy)
        self.key.setEnabled(not busy)

    def _submit(self) -> None:
        name = self.name.text().strip()
        if not name:
            self.error.setText("Please type a name first.")
            return
        key = self.key.text()
        if not key:
            self.error.setText("Please type the key your admin gave you.")
            return
        if not all(ch.isalnum() or ch in " ._-" for ch in name):
            self.error.setText("Use letters, numbers, spaces, dots, dashes or underscores.")
            return
        self.error.setText("")
        self.signed_in.emit(name, key)
        self.key.clear()  # do not keep the key on screen after it is sent
