"""Speech-to-text behind one interface.

Off by default. The optional engine (faster-whisper, with sounddevice for the microphone) is imported
only when the user picks it in Settings. Nothing here is installed by the app. If a package is
missing, the Voice screen says exactly what to install, and nothing crashes.
"""
from __future__ import annotations

import importlib
import math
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
    def start(self) -> None: ...  # begin listening; raises RuntimeError if it cannot
    def level(self) -> float: ...  # microphone level, 0.0 to 1.0, while listening
    def stop(self) -> str: ...  # stop listening and return the transcript ("" if nothing heard)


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

    def start(self) -> None:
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


class FasterWhisperBackend:
    """Local speech-to-text: records from the microphone with sounddevice, transcribes with faster-whisper.

    Both packages are optional and imported lazily through `import_module`, which tests replace.
    """

    name = "faster-whisper"

    def __init__(self, model_name: str, import_module: Callable[[str], Any] = importlib.import_module) -> None:
        self.model_name = model_name
        self._import = import_module
        self._model: Any = None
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

    def start(self) -> None:
        reason = self.unavailable_reason()
        if reason:
            raise RuntimeError(reason)
        sd = self._import("sounddevice")
        self._chunks = []
        self._level = 0.0
        try:
            self._stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                          callback=self._on_audio)
            self._stream.start()
        except Exception as exc:  # no microphone, or it is in use: say so, do not crash
            self._stream = None
            raise RuntimeError(f"The microphone could not start: {exc}") from exc

    def _on_audio(self, indata: Any, frames: int, time: Any, status: Any) -> None:
        samples = [float(row[0]) for row in indata]
        self._chunks.append(samples)
        if samples:
            rms = math.sqrt(sum(x * x for x in samples) / len(samples))
            self._level = min(1.0, rms * 4)  # a loud voice reads near full scale

    def level(self) -> float:
        return self._level if self._stream is not None else 0.0

    def stop(self) -> str:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._level = 0.0
        samples = [x for chunk in self._chunks for x in chunk]
        self._chunks = []
        if not samples:
            return ""
        try:
            if self._model is None:
                self._model = self._import("faster_whisper").WhisperModel(self.model_name, device="cpu",
                                                                         compute_type="int8")
            audio = self._import("numpy").asarray(samples, dtype="float32")
            segments, _info = self._model.transcribe(audio)
            return " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            raise RuntimeError(f"The speech model could not transcribe: {exc}") from exc


def build_voice_backend(engine: str, model_name: str, mock: bool) -> SpeechBackend:
    """Mock mode gets the fake. The real engine is used only when Settings picks it."""
    if mock:
        return FakeSpeechBackend()
    if engine == "faster-whisper":
        return FasterWhisperBackend(model_name or "base")
    return NoSpeechBackend()
