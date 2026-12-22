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


@dataclass(frozen=True)
class Press:
    """One press of the talk button. `number` names the press; `epoch` is the switch-off count when it began."""
    number: int
    epoch: int


class MicState:
    def __init__(self, mode: str = DEFAULT_MODE) -> None:
        self._lock = threading.Lock()
        self._mode = mode if mode in MODES else DEFAULT_MODE
        self._open = False
        self._presses = 0      # bumps on every press: only the newest press may release the mic
        self._off_epoch = 0    # bumps on every switch-off: a press begun before it is no longer current
        self._listeners: list[Callable[[MicSnapshot], None]] = []

    def snapshot(self) -> MicSnapshot:
        with self._lock:
            return MicSnapshot(self._mode, self._open)

    def subscribe(self, listener: Callable[[MicSnapshot], None]) -> None:
        self._listeners.append(listener)

    def _notify(self, snap: MicSnapshot) -> None:
        for listener in list(self._listeners):
            listener(snap)  # the window's listener only emits a Qt signal, so this is safe from any thread

    def request_open(self) -> Press | None:
        """Called on press. Returns the press, or None when listening is off."""
        with self._lock:
            if self._mode == OFF:
                return None
            self._presses += 1
            self._open = True
            press = Press(self._presses, self._off_epoch)
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)
        return press

    def allowed(self, press: Press) -> bool:
        """True while this press is the newest one, still held, and listening has not been switched off."""
        with self._lock:
            return (self._mode != OFF and self._open and press.number == self._presses
                    and press.epoch == self._off_epoch)

    def still_current(self, press: Press) -> bool:
        """True while listening has not been switched off since this press began. Release does not count:
        a person may release before the words are turned into text, and those words still count."""
        with self._lock:
            return self._mode != OFF and press.epoch == self._off_epoch

    def release(self, press: Press | None = None) -> None:
        """Called on release, or when a press fails. A stale press (an older one) is ignored."""
        with self._lock:
            if press is not None and press.number != self._presses:
                return
            self._open = False
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)

    def switch_off(self) -> None:
        """The one-tap kill switch: listening stops now and stays off until turned on again."""
        with self._lock:
            self._mode = OFF
            self._open = False
            self._off_epoch += 1
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)

    def switch_on(self) -> None:
        """Turns listening back on in push-to-talk. Does not open the mic."""
        with self._lock:
            self._mode = PUSH_TO_TALK
            snap = MicSnapshot(self._mode, self._open)
        self._notify(snap)
