"""Speech-to-text behind one interface.

Off by default. The optional engine (faster-whisper, with sounddevice for the microphone) is imported
only when the user picks it in Settings. Nothing here is installed by the app. If a package is
missing, the Voice screen says exactly what to install, and nothing crashes.
"""
from __future__ import annotations

import importlib
import math
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

NO_ENGINE = "No speech engine is installed in this build yet. Voice input is not available."
SAMPLE_RATE = 16000
ENGINE_PACKAGES = (("faster_whisper", "faster-whisper"), ("sounddevice", "sounddevice"))
INSTALL_HINT = "pip install faster-whisper sounddevice"


class SpeechBackend(Protocol):
    name: str

    def available(self) -> bool: ...
    def unavailable_reason(self) -> str: ...  # "" when available, else what to do
    def start(self, still_wanted: Callable[[], bool] | None = None) -> None: ...  # begin listening; raises RuntimeError if it cannot
    def level(self) -> float: ...  # microphone level, 0.0 to 1.0, while listening
    def stop(self) -> str: ...  # stop listening and return the transcript ("" if nothing heard)
    def discard(self) -> str: ...  # close the microphone and drop what it heard; returns "" or an error
    def end_capture(self) -> tuple[Any, str]: ...  # close the microphone at once; returns (audio, error)
    def transcribe(self, audio: Any) -> str: ...  # speech to text; slow, so it runs off the urgent path


class NoSpeechBackend:
    """The default: no engine, so voice input is off."""

    name = "none"

    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return NO_ENGINE

    def start(self) -> None:
        raise RuntimeError(NO_ENGINE)

    def level(self) -> float:
        return 0.0

    def stop(self) -> str:
        return ""

    def discard(self) -> str:
        return ""

    def end_capture(self) -> tuple[Any, str]:
        return [], ""

    def transcribe(self, audio: Any) -> str:
        return ""


@dataclass
class FakeSpeechBackend:
    """For tests and mock mode: a scripted transcript and microphone levels. It hears nothing real."""

    name: str = "fake"
    transcript: str = "remember I prefer short answers"
    levels: list[float] = field(default_factory=lambda: [0.2, 0.6, 0.4])
    listening: bool = False
    _index: int = 0

    def available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    def start(self, still_wanted: Callable[[], bool] | None = None) -> None:
        if still_wanted is not None and not still_wanted():
            raise RuntimeError(CANCELLED)
        if not self.listening:
            self.listening = True
            self._index = 0

    def level(self) -> float:
        if not self.listening or not self.levels:
            return 0.0
        value = self.levels[self._index % len(self.levels)]
        self._index += 1
        return value

    def stop(self) -> str:
        was_listening = self.listening
        self.listening = False
        return self.transcript if was_listening else ""

    def discard(self) -> str:
        self.listening = False
        return ""

    def end_capture(self) -> tuple[Any, str]:
        was_listening = self.listening
        self.listening = False
        return (self.transcript if was_listening else ""), ""

    def transcribe(self, audio: Any) -> str:
        return audio or ""


CANCELLED = "Listening stopped before the microphone opened."


def _close_stream(stream: Any) -> str:
    """Stops and closes a stream. Always closes, even when stop fails. Returns the error text, or "" if none."""
    error = ""
    try:
        stream.stop()
    except Exception as exc:  # the sound card can fail on stop: say so, but still close
        error = str(exc) or type(exc).__name__
    try:
        stream.close()
    except Exception as exc:
        error = error or str(exc) or type(exc).__name__
    return error


class FasterWhisperBackend:
    """Local speech-to-text: records from the microphone with sounddevice, transcribes with faster-whisper.

    Both packages are optional and imported lazily through `import_module`, which tests replace.

    Ownership: each start() begins a new session. Only the newest session may hold a stream or keep audio.
    stop() and discard() end the session, so a start that is still opening closes its own stream when it
    finishes, and audio that arrives late is dropped.
    """

    name = "faster-whisper"

    def __init__(self, model_name: str, import_module: Callable[[str], Any] = importlib.import_module) -> None:
        self.model_name = model_name
        self._import = import_module
        self._model: Any = None
        self._lock = threading.Lock()
        self._session = 0
        self._stream: Any = None
        self._chunks: list[list[float]] = []
        self._level = 0.0

    def _missing(self) -> list[str]:
        """Packages that are absent or broken. A package that raises anything on import (a missing DLL,
        a crash in a native library) counts as missing, so the app still opens and says what is wrong."""
        missing = []
        for module, package in ENGINE_PACKAGES:
            try:
                self._import(module)
            except BaseException as exc:  # noqa: BLE001 - SystemExit from a native library included
                if isinstance(exc, (KeyboardInterrupt,)):
                    raise
                missing.append(f"{package} (it did not load: {type(exc).__name__})")
        return missing

    def available(self) -> bool:
        return not self._missing()

    def unavailable_reason(self) -> str:
        missing = self._missing()
        if not missing:
            return ""
        return f"Voice needs {' and '.join(missing)}. Install it with: {INSTALL_HINT}"

    def start(self, still_wanted: Callable[[], bool] | None = None) -> None:
        reason = self.unavailable_reason()
        if reason:
            raise RuntimeError(reason)
        sd = self._import("sounddevice")
        with self._lock:
            # Checked under the same lock that discard() takes, so an off that lands first cancels this start.
            if still_wanted is not None and not still_wanted():
                raise RuntimeError(CANCELLED)
            self._session += 1
            mine = self._session
            old, self._stream = self._stream, None
            self._chunks = []
            self._level = 0.0
        if old is not None:
            _close_stream(old)  # an older stream never survives a newer start

        def on_audio(indata: Any, frames: int, time: Any, status: Any) -> None:
            self._on_audio(mine, indata)

        # Opening can be slow (an OS permission prompt, a busy device): it runs outside the lock.
        stream = None
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=on_audio)
            stream.start()
        except Exception as exc:  # no microphone, or it is in use: say so, do not crash
            if stream is not None:
                _close_stream(stream)
            raise RuntimeError(f"The microphone could not start: {exc}") from exc
        with self._lock:
            owned = self._session == mine
            if owned:
                self._stream = stream
        if not owned:  # stopped or discarded while it was opening: close it here, nothing keeps it
            _close_stream(stream)
            raise RuntimeError(CANCELLED)

    def _on_audio(self, session: int, indata: Any) -> None:
        samples = [float(row[0]) for row in indata]
        with self._lock:
            if session != self._session:  # a late block from a finished session
                return
            self._chunks.append(samples)
            if samples:
                rms = math.sqrt(sum(x * x for x in samples) / len(samples))
                self._level = min(1.0, rms * 4)  # a loud voice reads near full scale

    def level(self) -> float:
        with self._lock:
            return self._level if self._stream is not None else 0.0

    def _end_session(self) -> tuple[Any, list[float]]:
        with self._lock:
            self._session += 1
            stream, self._stream = self._stream, None
            samples = [x for chunk in self._chunks for x in chunk]
            self._chunks = []
            self._level = 0.0
        return stream, samples

    def end_capture(self) -> tuple[Any, str]:
        """Closes the microphone at once and hands back what it heard. Fast: no speech recognition here."""
        stream, samples = self._end_session()
        error = _close_stream(stream) if stream is not None else ""
        return samples, error

    def transcribe(self, audio: Any) -> str:
        """Speech to text for audio from end_capture. Slow the first time, because the model loads."""
        if not audio:
            return ""
        try:
            if self._model is None:
                self._model = self._import("faster_whisper").WhisperModel(self.model_name, device="cpu",
                                                                         compute_type="int8")
            samples = self._import("numpy").asarray(audio, dtype="float32")
            segments, _info = self._model.transcribe(samples)
            return " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            raise RuntimeError(f"The speech model could not transcribe: {exc}") from exc

    def stop(self) -> str:
        samples, error = self.end_capture()
        if error:
            raise RuntimeError(f"The microphone did not close cleanly: {error}")
        return self.transcribe(samples)

    def discard(self) -> str:
        """Closes the microphone and drops what it heard. No speech recognition runs. Returns "" or an error."""
        _samples, error = self.end_capture()
        return error


def build_voice_backend(engine: str, model_name: str, mock: bool) -> SpeechBackend:
    """Mock mode gets the fake. The real engine is used only when Settings picks it."""
    if mock:
        return FakeSpeechBackend()
    if engine == "faster-whisper":
        return FasterWhisperBackend(model_name or "base")
    return NoSpeechBackend()
