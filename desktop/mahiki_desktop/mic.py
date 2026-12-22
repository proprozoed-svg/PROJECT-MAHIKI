"""Microphone listening state: one place that knows whether the mic is open, and the one-tap off switch.

Two modes only:
- push_to_talk (the default): the mic opens while the person holds the talk button, and closes on release.
- off: the mic never opens. Turning listening off also closes it at once, and any start that is still
  in progress is cancelled by the generation check in `allowed`.

Nothing here touches audio or Qt. The window and the Voice screen read it and show it.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

PUSH_TO_TALK = "push_to_talk"
OFF = "off"
DEFAULT_MODE = PUSH_TO_TALK
MODES = (PUSH_TO_TALK, OFF)


@dataclass(frozen=True)
class MicSnapshot:
    mode: str
    open: bool

    @property
    def listening_allowed(self) -> bool:
        return self.mode != OFF


def indicator_text(snap: MicSnapshot) -> str:
    """Plain words for the mic indicator. Shown in the status bar and on the Voice screen."""
    if snap.mode == OFF:
        return "Mic: off. Listening is turned off."
    if snap.open:
        return "Mic: ON. Listening now."
    return "Mic: ready. Hold to talk."


class MicState:
    def __init__(self, mode: str = DEFAULT_MODE) -> None:
        self._lock = threading.Lock()
        self._mode = mode if mode in MODES else DEFAULT_MODE
        self._open = False
        self._generation = 0  # bumps on every switch-off, so an old press can never open the mic
        self._listeners: list[Callable[[MicSnapshot], None]] = []

    def snapshot(self) -> MicSnapshot:
        with self._lock:
            return MicSnapshot(self._mode, self._open)

    def subscribe(self, listener: Callable[[MicSnapshot], None]) -> None:
        self._listeners.append(listener)

    def _notify(self, snap: MicSnapshot) -> None:
        for listener in list(self._listeners):
            listener(snap)  # the window's listener only emits a Qt signal, so this is safe from any thread

    def request_open(self) -> int | None:
        """Called on press. Returns the generation to check later, or None when listening is off."""
        with self._lock:
            if self._mode == OFF:
                return None
            self._open = True
            gen = self._generation
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)
        return gen

    def allowed(self, generation: int) -> bool:
        """True while this press is still wanted: listening on, mic still requested, no switch-off since."""
        with self._lock:
            return self._mode != OFF and self._open and generation == self._generation

    def still_current(self, generation: int) -> bool:
        """True while listening has not been switched off since this press began (release does not count)."""
        with self._lock:
            return self._mode != OFF and generation == self._generation

    def release(self) -> None:
        """Called on release in push-to-talk."""
        with self._lock:
            self._open = False
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)

    def switch_off(self) -> None:
        """The one-tap kill switch: listening stops now and stays off until turned on again."""
        with self._lock:
            self._mode = OFF
            self._open = False
            self._generation += 1
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)

    def switch_on(self) -> None:
        """Turns listening back on in push-to-talk. Does not open the mic."""
        with self._lock:
            self._mode = PUSH_TO_TALK
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)
