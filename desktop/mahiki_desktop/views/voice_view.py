"""Voice screen: push to talk, a microphone level meter, and a transcript. Talks only to voice.SpeechBackend."""
from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QProgressBar, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .. import theme
from ..mic import OFF, MicState, Press, indicator_text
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
        self._pressed: Press | None = None   # the press the person is holding now
        self._opening: Press | None = None   # the press whose microphone is still opening
        self._sign_in_id = 0                 # bumps at sign-out: words still being worked out are then dropped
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
        """Called when Settings change the engine. The old engine's microphone is closed at once, and any press
        still opening on it is cancelled by the engine itself."""
        self._timer.stop()
        old, self.backend = self.backend, backend
        if self._pressed is not None:  # a press still queued or opening belongs to the old engine: cancel it
            press, self._pressed, self._opening = self._pressed, None, None
            self.mic.release(press)
        if old is not backend:
            self._runner.submit_urgent(old.discard, lambda _error: None, lambda _message: None)
        self.meter.setValue(0)
        self._show_availability()

    def _show_availability(self) -> None:
        reason = self.backend.unavailable_reason()
        self.talk.setEnabled(not reason)
        self.status.setText(reason or "Press and hold to talk. Release to stop.")

    def transcript_text(self) -> str:
        return self.transcript.toPlainText()

    def clear_transcript(self) -> None:
        """Clears the screen. Words still being worked out are dropped too, so they cannot appear afterwards."""
        self._sign_in_id += 1
        self.transcript.clear()

    def end_session(self) -> None:
        """Sign-out: stop the mic if it is open, forget the held press, drop every transcript in progress."""
        press, self._pressed, self._opening = self._pressed, None, None
        if press is not None:
            self.mic.release(press)
        self._timer.stop()
        self.meter.setValue(0)
        self.clear_transcript()
        self._runner.submit_urgent(self.backend.discard, lambda _error: None, lambda _message: None)
        self._show_availability()

    # --- press, release, and the kill switch ---------------------------------
    def _press(self) -> None:
        if self.backend.unavailable_reason():
            return
        press = self.mic.request_open()
        if press is None:
            self.status.setText("Listening is off. Turn it on first.")
            return
        self._pressed = press
        self._opening = press
        backend, mic = self.backend, self.mic
        sign_in = self._sign_in_id

        def start() -> None:
            # Still wanted: no switch-off since the press, the engine unchanged, and no sign-out since the press.
            backend.start(still_wanted=lambda: (mic.still_current(press) and self.backend is backend
                                                and self._sign_in_id == sign_in))

        # Opening the microphone can be slow: it runs off the UI thread.
        self._runner.submit(start, lambda _r: self._opened(press, backend, sign_in),
                            lambda message: self._start_failed(press, message))

    def _opened(self, press: Press, backend: SpeechBackend, sign_in: int) -> None:
        if self._opening == press:
            self._opening = None
        if self._pressed == press and self.mic.still_current(press) and self.backend is backend:
            self.status.setText("Listening... release to stop.")
            self._timer.start()
        elif self._pressed is None and self.mic.still_current(press):
            # Released while the microphone was still opening: close it now, and transcribe what it heard.
            self._stop_and_transcribe(press, backend, sign_in)
        # Otherwise listening was switched off or the engine changed: the discard closes the stream, and any
        # stream that opens late is closed by the engine itself.

    def _start_failed(self, press: Press, message: str) -> None:
        if self._opening == press:
            self._opening = None
        if self._pressed == press:
            self._pressed = None
        self.mic.release(press)
        self.talk.setEnabled(not self.backend.unavailable_reason())  # a failed open must not leave the button dead
        if self.mic.still_current(press):  # a failure of a press that is still current is shown; an old one is not
            self.status.setText(message)

    def _release(self) -> None:
        press, self._pressed = self._pressed, None
        if press is not None:
            self.mic.release(press)  # a release with no press has nothing to close
        self._timer.stop()
        self.meter.setValue(0)
        self.talk.setEnabled(False)  # stays off until the transcript is ready
        self.status.setText("Working out what you said...")
        if press is not None and self._opening == press:
            return  # still opening: _opened closes it once the microphone is open
        self._stop_and_transcribe(press, self.backend, self._sign_in_id)

    def _stop_and_transcribe(self, press: Press | None, backend: SpeechBackend, sign_in: int) -> None:

        def captured(result) -> None:
            # Closing the microphone is quick and runs on the urgent path, so a busy pool cannot keep it open.
            audio, error = result
            if error:
                self._release_failed(f"The microphone did not close cleanly: {error}")
                return
            if sign_in != self._sign_in_id:
                return  # signed out meanwhile: nothing is shown or kept
            if press is not None and not self.mic.still_current(press):
                self.talk.setEnabled(not self.backend.unavailable_reason())
                self.status.setText("Listening is off. Nothing was added.")
                return
            # Transcription can take seconds the first time the model loads: it runs on the shared pool.
            self._runner.submit(lambda: backend.transcribe(audio),
                                lambda text: self._transcribed(text, press, sign_in), self._release_failed)

        self._runner.submit_urgent(backend.end_capture, captured, self._release_failed)

    def _transcribed(self, text: str, press: Press | None, sign_in: int) -> None:
        self.talk.setEnabled(not self.backend.unavailable_reason())
        if sign_in != self._sign_in_id:
            return  # signed out while this was being worked out: the words are dropped
        if press is not None and not self.mic.still_current(press):
            self.status.setText("Listening is off. Nothing was added.")  # switched off while it was being heard
            return
        text = (text or "").strip()
        if text:
            self.transcript.appendPlainText(text)
            self.status.setText("Added to the transcript.")
        else:
            self.status.setText("Nothing heard.")

    def _release_failed(self, message: str) -> None:
        self.talk.setEnabled(not self.backend.unavailable_reason())
        self.status.setText(message)

    def _mic_changed_from_any_thread(self, snap) -> None:
        self.mic_changed.emit(snap)  # a Qt signal, so the labels are updated on the UI thread

    def _on_mic_changed(self, snap) -> None:
        self._show_mic(snap)
        if snap.mode == OFF:
            # The kill switch: close the microphone now, on the urgent pool, and drop what it heard.
            self._timer.stop()
            self.meter.setValue(0)
            self._runner.submit_urgent(self.backend.discard, self._discarded, self._release_failed)
            self.status.setText("Listening is off.")

    def _discarded(self, error: str) -> None:
        self.talk.setEnabled(not self.backend.unavailable_reason())
        if error:
            self.status.setText(error)

    def _show_mic(self, snap) -> None:
        self.mic_label.setText(indicator_text(snap))
        self.listen_toggle.setText(tr("Turn listening on") if not snap.listening_allowed else tr("Turn listening off"))

    def _toggle_listening(self) -> None:
        if self.mic.snapshot().listening_allowed:
            self.mic.switch_off()
        else:
            self.mic.switch_on()

    def _tick(self) -> None:
        level = max(0.0, min(1.0, float(self.backend.level())))
        self.meter.setValue(int(level * 100))
