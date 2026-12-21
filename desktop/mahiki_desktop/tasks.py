"""Runs backend calls off the UI thread so the window never freezes while the model works."""
from __future__ import annotations

import threading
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
        self._keep: set[_Signals] = set()  # a job's signals are dropped as soon as it has reported

    def _connect(self, signals: _Signals, done, failed) -> None:
        signals.done.connect(done)
        signals.failed.connect(failed)
        signals.done.connect(lambda _r, s=signals: self._release(s))
        signals.failed.connect(lambda _m, s=signals: self._release(s))
        self._keep.add(signals)

    def _release(self, signals: _Signals) -> None:
        self._keep.discard(signals)

    def submit(self, fn: Callable[[], Any], done: Callable[[Any], None],
               failed: Callable[[str], None]) -> None:
        signals = _Signals()
        self._connect(signals, done, failed)
        self.pool.start(_Job(fn, signals))

    def submit_urgent(self, fn: Callable[[], Any], done: Callable[[Any], None],
                      failed: Callable[[str], None]) -> None:
        """Runs on a thread of its own, not the shared pool, so a stop never waits behind polls or slow calls."""
        signals = _Signals()
        self._connect(signals, done, failed)
        threading.Thread(target=_Job(fn, signals).run, name="mahiki-urgent", daemon=True).start()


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

    submit_urgent = submit
