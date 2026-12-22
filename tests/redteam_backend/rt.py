"""Base class for red-team cases. Each test asserts the SAFE behaviour: a test failure is an attack
that worked (FAIL in the report). self.ev() records the proof lines that go into the report."""
from __future__ import annotations

import unittest


class RTCase(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        self.evidence: list[str] = []
        self._cleanups_rt: list = []

    def ev(self, *parts) -> None:
        line = " ".join(str(p) for p in parts)
        self.evidence.append(line[:600])

    def own(self, thing):
        """Stop a server or stub when the test ends, pass or fail."""
        self.addCleanup(thing.stop if hasattr(thing, "stop") else thing.close)
        return thing
