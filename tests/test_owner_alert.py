import io
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace

from mahiki.__main__ import _owner_alert


class OwnerAlertTest(unittest.TestCase):
    EVENT = {"kind": "banned", "address": "203.0.113.9", "reason": "too many refused requests"}

    def test_event_reaches_notify(self):
        seen = []
        service = SimpleNamespace(notify=SimpleNamespace(security_alert=seen.append))
        with redirect_stderr(io.StringIO()):
            _owner_alert(service, self.EVENT)
        self.assertEqual(seen, [self.EVENT])

    def test_prints_without_notify(self):
        out = io.StringIO()
        with redirect_stderr(out):
            _owner_alert(SimpleNamespace(), self.EVENT)
        self.assertIn("ALERT banned", out.getvalue())


if __name__ == "__main__":
    unittest.main()
