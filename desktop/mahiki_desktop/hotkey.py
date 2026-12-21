"""System-wide hotkey for "Stop all my tasks". Off by default; needs the optional pynput package.

Interface: GlobalHotkey (start, stop, available, unavailable_reason). The real backend imports pynput
only when it is asked to start, so the app runs without it. pynput is not in requirements.txt.
The callback runs on pynput's own thread, so the app hands it to the Qt thread through a signal.
"""
from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

INSTALL_HINT = "pip install pynput"
COMBO = "<ctrl>+<shift>+k"  # pynput's spelling of Ctrl+Shift+K
COMBO_TEXT = "Ctrl+Shift+K"


class GlobalHotkey:
    """The interface. Subclasses decide how the key is watched."""

    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return "No system-wide hotkey backend."

    def start(self, on_press: Callable[[], None]) -> None:
        raise RuntimeError(self.unavailable_reason())

    def stop(self) -> None:
        return None


class NoGlobalHotkey(GlobalHotkey):
    """The default: nothing is watched."""


class PynputHotkey(GlobalHotkey):
    def __init__(self, import_module: Callable[[str], Any] = importlib.import_module) -> None:
        self._import = import_module
        self._listener = None

    def _module(self) -> Any | None:
        try:
            return self._import("pynput.keyboard")
        except BaseException as exc:  # noqa: BLE001 - a broken install must not stop the app opening
            if isinstance(exc, KeyboardInterrupt):
                raise
            return None

    def available(self) -> bool:
        return self._module() is not None

    def unavailable_reason(self) -> str:
        if self.available():
            return f"Ready. {COMBO_TEXT} stops your tasks from any window."
        return f"Not installed. The optional package is needed: {INSTALL_HINT}"

    def start(self, on_press: Callable[[], None]) -> None:
        keyboard = self._module()
        if keyboard is None:
            raise RuntimeError(self.unavailable_reason())
        self.stop()
        self._listener = keyboard.GlobalHotKeys({COMBO: on_press})
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


def build_global_hotkey(enabled: bool, import_module: Callable[[str], Any] | None = None) -> GlobalHotkey:
    """Off unless the user turned it on in Settings."""
    if not enabled:
        return NoGlobalHotkey()
    return PynputHotkey(import_module or importlib.import_module)
