"""Mahiki companion: a static 2D placeholder drawn with QPainter shapes. No art files, no new packages.

It shows four states that follow existing app events: idle, listening (voice button held),
thinking (request in flight), speaking (reply arrived; it settles back to idle).
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..text import plain_label

STATES = ("idle", "listening", "thinking", "speaking")
SETTLE_MS = 1500  # how long "speaking" lasts before it returns to idle


class _Face(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.state = "idle"
        self.setFixedSize(72, 72)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt name)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        d = 64.0
        face = QRectF(4, 4, d, d)
        p.setPen(QPen(QColor(theme.BORDER), 2))
        p.setBrush(QColor(theme.SURFACE_2))
        p.drawEllipse(face)
        left = face.left() + d * 0.36
        right = face.left() + d * 0.64
        eye_y = face.top() + d * 0.42
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TEXT))
        for x in (left, right):
            p.drawEllipse(QPointF(x, eye_y), d * 0.06, d * 0.06)
        mouth_y = face.top() + d * 0.66
        mid = face.left() + d * 0.5
        if self.state == "idle":
            p.setPen(QPen(QColor(theme.ACCENT), 3))
            p.drawLine(QPointF(left, mouth_y), QPointF(right, mouth_y))
        elif self.state == "listening":
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(QPointF(mid, mouth_y), d * 0.07, d * 0.07)
        elif self.state == "thinking":
            p.setPen(QPen(QColor(theme.ACCENT), 3))
            p.drawLine(QPointF(left, mouth_y), QPointF(right, mouth_y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.WARN))
            for dx in (-0.14, 0.0, 0.14):
                p.drawEllipse(QPointF(mid + d * dx, face.top() + d * 0.2), d * 0.04, d * 0.04)
        elif self.state == "speaking":
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(QRectF(left, mouth_y - d * 0.06, right - left, d * 0.12))
        p.end()


class CompanionWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("companion")
        self._face = _Face()
        self._caption = plain_label("")
        self._caption.setProperty("role", "muted")
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.set_state("idle"))
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self._face, 0, Qt.AlignmentFlag.AlignLeft)
        col.addWidget(self._caption)
        self.set_state("idle")

    @property
    def state(self) -> str:
        return self._face.state

    def set_state(self, state: str) -> None:
        if state not in STATES:
            raise ValueError(f"unknown companion state: {state}")
        self._timer.stop()
        self._face.state = state
        self._face.update()
        self._caption.setText(f"Mahiki: {state}")
        self.setAccessibleName(f"Mahiki companion, {state}")

    def speak_then_settle(self) -> None:
        """Shows 'speaking' for a moment after a reply arrives, then returns to idle."""
        self.set_state("speaking")
        self._timer.start(SETTLE_MS)
