"""Runs backend calls off the UI thread so the window never freezes while the model works."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _Signals) -> None:
        super().__init__()
        self.fn = fn
        self.signals = signals

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as exc:  # the message is shown to the user; no request content is logged
            self.signals.failed.emit(str(exc) or exc.__class__.__name__)
            return
        self.signals.done.emit(result)


class ThreadRunner:
    """Submit a function; `done` gets its result, `failed` gets an error message. Both run on the UI thread."""

    def __init__(self, pool: QThreadPool | None = None) -> None:
        self.pool = pool or QThreadPool.globalInstance()
        self._keep: list[_Signals] = []

    def submit(self, fn: Callable[[], Any], done: Callable[[Any], None],
               failed: Callable[[str], None]) -> None:
        signals = _Signals()
        signals.done.connect(done)
        signals.failed.connect(failed)
        self._keep.append(signals)
        self.pool.start(_Job(fn, signals))


class SyncRunner:
    """Runs the function on the calling thread. Used in tests so results are ready at once."""

    def submit(self, fn: Callable[[], Any], done: Callable[[Any], None],
               failed: Callable[[str], None]) -> None:
        try:
            result = fn()
        except Exception as exc:
            failed(str(exc) or exc.__class__.__name__)
            return
        done(result)
