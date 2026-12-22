"""Attacks on the listen off switch (PR #39). Needs PySide6 and numpy.
Run: QT_QPA_PLATFORM=offscreen python mic_probes.py <checkout> [ids]

Uses the real FasterWhisperBackend, VoiceView and thread pool. Only the sound card and the speech model are fakes.
"""
import os
import sys
import threading
import time
import types

from common import main, probe

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.abspath(sys.argv[1]), "desktop"))
from PySide6.QtCore import QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop.mic import MicState  # noqa: E402
from mahiki_desktop.tasks import ThreadRunner  # noqa: E402
from mahiki_desktop.views.voice_view import VoiceView  # noqa: E402
from mahiki_desktop.voice import FasterWhisperBackend  # noqa: E402

APP = QApplication.instance() or QApplication([])


class Card:
    """A fake sound card. `opening` holds one event per stream: that stream opens only when its event is set."""

    def __init__(self):
        self.streams, self.opening, self.break_stop = [], [], False
        self.transcribed, self.model_wait = 0, None

    def load(self, name):
        if name == "numpy":
            import numpy
            return numpy
        if name == "sounddevice":
            return types.SimpleNamespace(InputStream=lambda **kw: Stream(self, kw["callback"]))
        card = self

        class Model:
            def __init__(self, *a, **k): pass

            def transcribe(self, audio):
                card.transcribed += 1
                if card.model_wait:
                    card.model_wait.wait(15)
                return [types.SimpleNamespace(text="secret words")], None
        return types.SimpleNamespace(WhisperModel=Model)

    def live(self):
        return [i for i, s in enumerate(self.streams) if s.on]


class Stream:
    def __init__(self, card, callback):
        self.card, self.callback, self.on = card, callback, False
        i = len(card.streams)
        card.streams.append(self)
        if i < len(card.opening):
            card.opening[i].wait(15)

    def start(self):
        self.on = True
        self.callback([[0.1]] * 10, 10, None, None)

    def stop(self):
        if self.card.break_stop:
            raise OSError("device error")
        self.on = False

    abort = stop

    def close(self, *a):
        self.on = False


def rig(threads=4, card=None):
    card = card or Card()
    pool = QThreadPool()
    pool.setMaxThreadCount(threads)
    view = VoiceView(FasterWhisperBackend("base", card.load), ThreadRunner(pool), MicState())
    view.pool = pool  # keep it alive
    return card, view


def pump(until=lambda: False, seconds=1.0):
    end = time.time() + seconds
    while time.time() < end and not until():
        APP.processEvents()
        time.sleep(0.005)
    APP.processEvents()
    return until()


def ev(n):
    return [threading.Event() for _ in range(n)]


@probe("V01", "High", "off closes the mic even when the shared thread pool is busy")
def _():
    card, v = rig(2)
    v.talk.pressed.emit()
    pump(lambda: card.live())
    block = threading.Event()
    for _ in range(2):  # chat, polls and transcription share this pool in the app
        v._runner.submit(lambda: block.wait(15), lambda _r: None, lambda _m: None)
    v.mic.switch_off()
    closed = pump(lambda: not card.live(), 3)
    label = v.mic_label.text()
    return "" if closed else f"mic still recording 3 s after off, while the label says {label!r}"


@probe("V02", "High", "off then on then press, while the first press is still opening, leaves no stream behind")
def _():
    card = Card()
    card.opening = ev(1)
    card, v = rig(4, card)
    v.talk.pressed.emit()
    pump(lambda: card.streams)
    v.mic.switch_off()
    pump(seconds=0.1)
    v.mic.switch_on()
    v.talk.pressed.emit()
    pump(lambda: 1 in card.live(), 1)
    card.opening[0].set()
    pump(seconds=0.3)
    v.talk.released.emit()
    pump(seconds=0.5)
    v.mic.switch_off()
    pump(seconds=1)
    return f"stream {card.live()} still recording after release and off, label {v.mic_label.text()!r}" if card.live() else ""


@probe("V03", "High", "off after release throws the transcript away")
def _():
    card, v = rig()
    card.model_wait = threading.Event()
    v.talk.pressed.emit()
    pump(lambda: card.live())
    v.talk.released.emit()  # with a mouse, the person always releases before clicking off
    pump(lambda: card.transcribed)
    v.mic.switch_off()
    pump(seconds=0.2)
    card.model_wait.set()
    pump(lambda: v.transcript_text(), 1)
    return f"after off, the screen still added {v.transcript_text()!r}" if v.transcript_text() else ""


@probe("V04", "Medium", "off does not run speech recognition on the recording")
def _():
    card, v = rig()
    v.talk.pressed.emit()
    pump(lambda: card.live())
    v.mic.switch_off()
    pump(lambda: card.transcribed, 1)
    return "the discarded recording was still fed to the speech model" if card.transcribed else ""


@probe("V05", "High", "a mic that opens slowly after release does not stay open")
def _():
    card = Card()
    card.opening = ev(1)
    card, v = rig(4, card)
    v.talk.pressed.emit()
    pump(lambda: card.streams)
    v.talk.released.emit()
    pump(seconds=10.5)  # the release job waits 10 s, then stops nothing
    card.opening[0].set()  # e.g. the person answers the OS microphone prompt
    pump(seconds=1)
    return f"mic recording with nobody holding the button, label {v.mic_label.text()!r}" if card.live() else ""


@probe("V06", "Medium", "an error from the sound card on stop still closes the stream")
def _():
    card, v = rig()
    v.talk.pressed.emit()
    pump(lambda: card.live())
    card.break_stop = True
    v.mic.switch_off()
    pump(lambda: not card.live(), 1)
    return "stop() failed, close() was never tried, and nothing was shown" if card.live() else ""


@probe("V07", "Medium", "changing the engine while the mic is opening does not leave it open")
def _():
    card = Card()
    card.opening = ev(1)
    card, v = rig(4, card)
    v.talk.pressed.emit()
    pump(lambda: card.streams)
    v.set_backend(FasterWhisperBackend("small", Card().load))
    pump(seconds=0.2)
    card.opening[0].set()
    pump(seconds=0.3)
    v.mic.switch_off()
    pump(seconds=1)
    return "the old engine keeps recording and off does not reach it" if card.live() else ""


@probe("V08", "Medium", "an old cancelled press does not mark a new open mic as closed")
def _():
    card = Card()
    card.opening = ev(1)
    card, v = rig(4, card)
    v.talk.pressed.emit()
    pump(lambda: card.streams)
    v.mic.switch_off()
    v.mic.switch_on()
    v.talk.pressed.emit()
    pump(lambda: 1 in card.live(), 1)
    card.opening[0].set()
    pump(seconds=0.4)
    return f"mic is recording and the label says {v.mic_label.text()!r}" if card.live() and "ON" not in v.mic_label.text() else ""


@probe("V09", "Low", "the screen never says Listening after off")
def _():
    card, v = rig()
    v.talk.pressed.emit()
    end = time.time() + 2
    while not card.live() and time.time() < end:  # the press finished, but its result is not delivered yet
        time.sleep(0.01)
    time.sleep(0.1)
    v.mic.switch_off()
    pump(seconds=0.4)
    return f"status {v.status.text()!r}, meter timer running: {v._timer.isActive()}" if (
        v._timer.isActive() or v.status.text().startswith("Listening...")) else ""


@probe("V10", "High", "a press after off is refused")
def _():
    card, v = rig()
    v.mic.switch_off()
    for _ in range(20):
        v.talk.pressed.emit()
        v.talk.released.emit()
    pump(seconds=0.5)
    return "a stream was opened" if card.streams else ""


@probe("V11", "High", "press and off at the same moment, 40 rounds")
def _():
    for i in range(40):
        card, v = rig()
        v.talk.pressed.emit()
        time.sleep((i % 8) * 0.0005)
        v.mic.switch_off()
        if not pump(lambda: len(card.streams) > 0 and not card.live(), 0.25) and card.live():
            return f"round {i}: still open"
    return ""


@probe("V12", "Low", "the audio buffer is empty after off")
def _():
    card, v = rig()
    v.talk.pressed.emit()
    pump(lambda: card.live())
    v.mic.switch_off()
    pump(lambda: not card.live(), 1)
    card.streams[0].callback([[0.5]] * 10, 10, None, None)  # a late block from the audio thread
    pump(seconds=0.3)
    return "a late audio block is kept in memory after off" if v.backend._chunks else ""


@probe("V13", "Medium", "signing out clears the voice transcript")
def _():
    import tempfile

    from mahiki_desktop.main_window import MainWindow
    from mahiki_desktop.store import make_qsettings
    from mahiki_desktop.tasks import SyncRunner
    w = MainWindow(make_qsettings(os.path.join(tempfile.mkdtemp(), "s.ini")), runner=SyncRunner(), mock=True)
    w.voice_view.talk.pressed.emit()
    w.voice_view.talk.released.emit()
    before = w.voice_view.transcript_text()
    out = next((getattr(w, n) for n in ("sign_out", "_sign_out", "logout") if hasattr(w, n)), None)
    if not before or out is None:
        raise SystemExit("probe could not set up")
    out()
    return "the next person who signs in sees the last person's words" if w.voice_view.transcript_text() else ""


if __name__ == "__main__":
    sys.exit(main(__file__))
