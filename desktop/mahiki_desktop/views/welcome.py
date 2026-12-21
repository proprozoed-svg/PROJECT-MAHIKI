"""First-run welcome: what Mahiki can do today and what is not built yet. Shown once after sign-in."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..text import plain_label

CAN_DO = (
    "Sign in with your name, your key, and this computer's device key. Your own key is never saved.",
    "Chat with Mahiki. Answers come from the local model in Ollama, when it is running.",
    "Ask Mahiki to remember things, and forget any fact on the Memory screen.",
    "Nothing that deletes a file runs until you press Approve. Approve runs that one action once.",
    "Make background tasks. Dry run is on by default, so a new task only logs what it would do.",
    "Stop all your own tasks with one button, on the screen or in the tray.",
    "Keep your chats in a list on the Chat screen, and open or delete any of them.",
    "See the Audit screen: what the tools did, what you approved or denied, and whether the audit log checks out.",
    "A small static face on the Chat screen shows idle, listening, thinking or speaking. Hide it in Settings.",
)

NOT_YET = (
    "Real chat answers need Ollama and a model running on this computer. Without them, a reply says the model failed.",
    "Background tasks are early. The server decides which tools they may use, and the app only shows them.",
    "No installer yet. Run the app from its folder. Packaging for Windows, macOS and Linux is not built.",
    "Windows and macOS are not tested yet. The app has only run on Linux here.",
    "The tray icon and desktop notifications are not checked on a real desktop yet.",
    "Stop all my tasks stops only your tasks. A stop for everyone is for the server admin, on the command line.",
    "No backup or export yet.",
    "Voice has a screen. Its speech engine (faster-whisper) is optional and off by default. It is not installed here, and no real microphone was tested.",
    "The face on Chat is a placeholder drawn with shapes. Not started: real avatar art, browser control, and control of your whole computer.",
)


def _item(text: str) -> QWidget:
    line = plain_label(f"\u2022  {text}")
    line.setWordWrap(True)
    return line


def _heading(text: str) -> QWidget:
    label = plain_label(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class WelcomeDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Welcome to Mahiki")
        self.setObjectName("welcome")
        title = plain_label(tr("Welcome to Mahiki"))
        theme.style_title(title)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.addWidget(title)
        col.addWidget(plain_label(tr("Here is what works today, and what is not built yet.")))
        col.addWidget(_heading("What you can do now"))
        for line in CAN_DO:
            col.addWidget(_item(line))
        col.addWidget(_heading("Not built yet"))
        for line in NOT_YET:
            col.addWidget(_item(line))
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(holder)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        got = QPushButton(tr("Got it"))
        got.setProperty("role", "primary")
        got.setAccessibleName("Got it: close the welcome")
        got.clicked.connect(self.accept)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll, 1)
        outer.addWidget(got, 0, Qt.AlignmentFlag.AlignRight)
        self.resize(560, 560)
