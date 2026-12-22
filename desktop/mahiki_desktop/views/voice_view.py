"""Voice screen: push to talk, a microphone level meter, and a transcript. Talks only to voice.SpeechBackend."""
from __future__ import annotations

import threading

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QProgressBar, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..mic import OFF, MicState, indicator_text
from ..tasks import SyncRunner
from ..text import plain_label
from ..voice import SpeechBackend


class VoiceView(QWidget):
    mic_changed = Signal(object)

    def __init__(self, backend: SpeechBackend, runner=None, mic: MicState | None = None) -> None:
        super().__init__()
        self.setObjectName("voice")
        self.backend = backend
        self.mic = mic or MicState()
        self._generation: int | None = None
        self._runner = runner or SyncRunner()  # the transcript work runs off the UI thread in the app
        title = plain_label(tr("Voice"))
        theme.style_title(title)
        self.status = plain_label(tr(""))
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.talk = QPushButton(tr("Hold to talk"))
        self.talk.setProperty("role", "primary")
        self.talk.setMinimumHeight(64)
        self.talk.setAccessibleName("Push to talk")
        self.talk.pressed.connect(self._press)
        self.talk.released.connect(self._release)
        self.mic_label = plain_label("")
        self.mic_label.setAccessibleName("Mic indicator")
        self.mic_label.setWordWrap(True)
        self.listen_toggle = QPushButton("")
        self.listen_toggle.setMinimumHeight(56)
        self.listen_toggle.setAccessibleName("Turn listening on or off")
        self.listen_toggle.clicked.connect(self._toggle_listening)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setValue(0)
        self.meter.setTextVisible(False)
        self.meter.setAccessibleName("Microphone level")
        self.transcript = QPlainTextEdit()
        self.transcript.setReadOnly(True)
        self.transcript.setPlaceholderText(tr("What you say appears here, one line per press."))
        self.transcript.setAccessibleName("Transcript")
        note = plain_label(tr("Nothing you say is sent to Mahiki from this screen yet."))
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        col = QVBoxLayout(self)
        col.addWidget(title)
        col.addWidget(self.status)
        col.addWidget(self.mic_label)
        col.addWidget(self.listen_toggle)
        col.addWidget(self.talk)
        col.addWidget(self.meter)
        col.addWidget(self.transcript, 1)
        col.addWidget(note)
        self.mic_changed.connect(self._on_mic_changed)
        self.mic.subscribe(self._mic_changed_from_any_thread)
        self._show_availability()
        self._show_mic(self.mic.snapshot())

    def set_backend(self, backend: SpeechBackend) -> None:
        """Called when Settings change the engine. The old engine's microphone stream is closed, off the UI thread."""
        self._timer.stop()
        old, self.backend = self.backend, backend
        if old is not backend:
            self._runner.submit(old.stop, lambda _text: None, lambda _message: None)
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
        gen = self.mic.request_open()
        if gen is None:
            self.status.setText("Listening is off. Turn it on first.")
            return
        # Opening the microphone can be slow: it runs off the UI thread. Release waits for it to finish first.
        started = threading.Event()
        self._started = started
        backend = self.backend
        mic = self.mic

        def start() -> None:
            try:
                backend.start()
            finally:
                started.set()
            if not mic.still_current(gen):  # switched off while the microphone was opening: close it again
                backend.stop()
                raise RuntimeError("Listening was turned off.")

        self._runner.submit(start, lambda _r: self._listening(), self._start_failed)

    def _listening(self) -> None:
        self.status.setText("Listening... release to stop.")
        self._timer.start()

    def _start_failed(self, message: str) -> None:
        self.mic.release()
        self.status.setText(message)

    def _mic_changed_from_any_thread(self, snap) -> None:
        self.mic_changed.emit(snap)  # a Qt signal, so the labels are updated on the UI thread

    def _on_mic_changed(self, snap) -> None:
        self._show_mic(snap)
        if snap.mode == OFF:
            # The kill switch: stop the microphone now. Any transcript it had is thrown away, not added.
            self._timer.stop()
            self.meter.setValue(0)
            self._runner.submit(self.backend.stop, lambda _t: None, lambda _m: None)
            self.status.setText("Listening is off.")

    def _show_mic(self, snap) -> None:
        self.mic_label.setText(indicator_text(snap))
        self.listen_toggle.setText(tr("Turn listening on") if not snap.listening_allowed else tr("Turn listening off"))

    def _toggle_listening(self) -> None:
        if self.mic.snapshot().listening_allowed:
            self.mic.switch_off()
        else:
            self.mic.switch_on()

    def _release(self) -> None:
        self.mic.release()
        self._timer.stop()
        self.meter.setValue(0)
        self.talk.setEnabled(False)  # stays off until the transcript is ready
        self.status.setText("Working out what you said...")
        # Transcription can take seconds the first time the model loads: it runs off the UI thread.
        started = getattr(self, "_started", None)
        backend = self.backend

        def stop() -> str:
            if started is not None:
                started.wait(10)  # never stop before the microphone has been opened
            return backend.stop()

        self._runner.submit(stop, self._transcribed, self._release_failed)

    def _transcribed(self, text: str) -> None:
        self.talk.setEnabled(not self.backend.unavailable_reason())
        text = (text or "").strip()
        if text:
            self.transcript.appendPlainText(text)
            self.status.setText("Added to the transcript.")
        else:
            self.status.setText("Nothing heard.")

    def _release_failed(self, message: str) -> None:
        self.talk.setEnabled(not self.backend.unavailable_reason())
        self.status.setText(message)

    def _tick(self) -> None:
        level = max(0.0, min(1.0, float(self.backend.level())))
        self.meter.setValue(int(level * 100))
