"""Speech-to-text behind one interface. This build has no audio library: a real engine is added later behind it."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

NO_ENGINE = "No speech engine is installed in this build yet. Voice input is not available."


class SpeechBackend(Protocol):
    name: str

    def available(self) -> bool: ...
    def start(self) -> None: ...  # begin listening; raises RuntimeError if it cannot
    def level(self) -> float: ...  # microphone level, 0.0 to 1.0, while listening
    def stop(self) -> str: ...  # stop listening and return the transcript ("" if nothing heard)


class NoSpeechBackend:
    """The default in this build: no engine, so voice input is off."""

    name = "none"

    def available(self) -> bool:
        return False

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
