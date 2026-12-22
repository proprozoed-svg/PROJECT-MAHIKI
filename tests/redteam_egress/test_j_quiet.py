"""J. Quiet hours edge cases (32-34)."""
import datetime as dt
import json
import sys
import unittest
from zoneinfo import ZoneInfo

from mahiki import policy as policy_mod
from mahiki.policy import PolicyError, QuietHours, parse


def at(zone, y, mo, d, h, mi, s=0, fold=0):
    return dt.datetime(y, mo, d, h, mi, s, tzinfo=ZoneInfo(zone), fold=fold).timestamp()


class J(unittest.TestCase):
    def test_a32_boundaries(self):
        q = parse(json.dumps({"version": 1, "quiet_hours": {"start": "23:00", "end": "07:00", "timezone": "Asia/Kolkata"}})).quiet
        z = "Asia/Kolkata"
        got = [q.active(at(z, 2026, 12, 21, 22, 59, 59)), q.active(at(z, 2026, 12, 21, 23, 0, 0)),
               q.active(at(z, 2026, 12, 22, 6, 59, 59)), q.active(at(z, 2026, 12, 22, 7, 0, 0)),
               q.active(at(z, 2026, 12, 22, 0, 0, 0))]
        self.assertEqual(got, [False, True, True, False, True])

    def test_a33_dst_gap_window_is_never_quiet(self):
        """London 2026-03-29 01:00-02:00 does not exist. A 01:15-01:45 window never pauses that night, and
        nothing tells the owner. Report: documented behaviour is missing (policy.py docstring says
        'daylight saving is followed' only)."""
        q = parse(json.dumps({"version": 1, "quiet_hours": {"start": "01:15", "end": "01:45", "timezone": "Europe/London"}})).quiet
        start = dt.datetime(2026, 3, 29, 0, 0, tzinfo=dt.timezone.utc).timestamp()
        paused_minutes = sum(q.active(start + 60 * m) for m in range(180))
        doc = (policy_mod.__doc__ or "") + (QuietHours.__doc__ or "") + (QuietHours.active.__doc__ or "")
        self.assertTrue(paused_minutes > 0 or "gap" in doc.lower() or "skipped" in doc.lower(),
                        "the window falls in the DST gap: 0 paused minutes and no documented behaviour")

    def test_a33_dst_fold_paused_both_times(self):
        q = parse(json.dumps({"version": 1, "quiet_hours": {"start": "01:15", "end": "01:45", "timezone": "Europe/London"}})).quiet
        z = "Europe/London"
        first, second = at(z, 2026, 10, 25, 1, 30, fold=0), at(z, 2026, 10, 25, 1, 30, fold=1)
        self.assertEqual(second - first, 3600)
        self.assertEqual([q.active(first), q.active(second)], [True, True])

    def test_a34_zone_names_fail_closed_and_stay_in_tzdata(self):
        opened = []

        def hook(event, args):
            if event == "open" and args and isinstance(args[0], (str, bytes)):
                opened.append(args[0] if isinstance(args[0], str) else args[0].decode(errors="replace"))
        sys.addaudithook(hook)
        bad = ["../../etc/passwd", "Etc/GMT+14", "UTC\x00", "C:/Windows", "/etc/localtime", "etc/../../passwd",
               "Europe/London/", "America", "", " UTC", "Europe\\London", "zone.tab", "tzdata.zi", "leapseconds",
               "posixrules/../../etc/passwd", "~/x", "%2e%2e/etc/passwd"]
        accepted = []
        for name in bad:
            opened.clear()
            try:
                parse(json.dumps({"version": 1, "quiet_hours": {"start": "23:00", "end": "07:00", "timezone": name}}))
                accepted.append(name)
            except PolicyError:
                pass
            outside = [p for p in opened if "zoneinfo" not in p and "tzdata" not in p and not p.endswith(".py")
                       and "__pycache__" not in p]
            self.assertEqual(outside, [], f"{name!r} opened files outside tzdata")
        self.assertEqual(accepted, [], "accepted as a zone")
