"""Voice screen: push to talk, a microphone level meter, and a transcript. Talks only to voice.SpeechBackend."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QProgressBar, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..text import plain_label
from ..voice import SpeechBackend


class VoiceView(QWidget):
    def __init__(self, backend: SpeechBackend) -> None:
        super().__init__()
        self.setObjectName("voice")
        self.backend = backend
        title = plain_label("Voice")
        theme.style_title(title)
        self.status = plain_label("")
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.talk = QPushButton("Hold to talk")
        self.talk.setProperty("role", "primary")
        self.talk.setMinimumHeight(64)
        self.talk.setAccessibleName("Push to talk")
        self.talk.pressed.connect(self._press)
        self.talk.released.connect(self._release)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setValue(0)
        self.meter.setTextVisible(False)
        self.meter.setAccessibleName("Microphone level")
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setPlaceholderText("What you say appears here, one line per press.")
        self.transcript.setAccessibleName("Transcript")
        note = plain_label("Nothing you say is sent to Mahiki from this screen yet.")
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.status)
        col.addWidget(self.talk)
        col.addWidget(self.meter)
        col.addWidget(self.transcript, 1)
        col.addWidget(note)
        self._show_availability()

    def set_backend(self, backend: SpeechBackend) -> None:
        """Called when Settings change the engine. Stops any recording in progress first."""
        self._timer.stop()
        self.backend = backend
        self.meter.setValue(0)
        self._show_availability()

    def _show_availability(self) -> None:
        reason = self.backend.unavailable_reason()
        self.talk.setEnabled(not reason)
        self.status.setText(reason or "Press and hold to talk. Release to stop.")

    def transcript_text(self) -> str:
        return self.transcript.toPlainText()

    def _press(self) -> None:
        if self.backend.unavailable_reason():
            return
        try:
            self.backend.start()
        except RuntimeError as exc:
            self.status.setText(str(exc))
            return
        self.status.setText("Listening... release to stop.")
        self._timer.start()

    def _release(self) -> None:
        self._timer.stop()
        self.meter.setValue(0)
        try:
            text = self.backend.stop().strip()
        except RuntimeError as exc:
            self.status.setText(str(exc))
            return
        if text:
            self.transcript.appendPlainText(text)
            self.status.setText("Added to the transcript.")
        else:
            self.status.setText("Nothing heard.")

    def _tick(self) -> None:
        level = max(0.0, min(1.0, float(self.backend.level())))
        self.meter.setValue(int(level * 100))
