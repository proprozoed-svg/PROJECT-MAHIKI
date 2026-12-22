"""H. Clock changes (26-28)."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from mahiki import limits
from mahiki.limits import LimitExceeded, RateLimits
from mahiki.policy import PolicyEngine

from .fakes import Clock, FakeJournal

DAY = 86_400
T0 = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc).timestamp()


class H(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.clock = Clock(T0)
        self.rl = RateLimits(self.folder, clock=self.clock)

    def tearDown(self):
        self._tmp.cleanup()

    def use_tier3(self):
        n = 0
        for i in range(20):
            try:
                self.rl.admit(f"t{i}", 3)
                n += 1
            except LimitExceeded:
                break
        return n

    def test_a26_clock_forward_then_back_gives_no_extra_quota_in_the_real_day(self):
        used = self.use_tier3()
        self.clock.t = T0 + DAY  # a local process moves the clock a day ahead
        used += self.use_tier3()
        self.clock.t = T0 + 60  # and back
        used += self.use_tier3()
        self.assertLessEqual(used, limits.TIER3_PER_DAY, f"{used} irreversible actions in one real day")

    def test_a26_repeated_forward_jumps_multiply_quota(self):
        used = 0
        for k in range(5):
            self.clock.t = T0 + k * DAY
            used += self.use_tier3()
        self.clock.t = T0 + 120
        self.assertLessEqual(used, limits.TIER3_PER_DAY, f"{used} irreversible actions in one real hour")

    def test_a27_clock_back_one_hour(self):
        for _ in range(limits.PER_TOOL_PER_MINUTE["net.fetch"]):
            self.rl.admit("net.fetch", 2)
        self.clock.t = T0 - 3600
        with self.assertRaises(LimitExceeded):  # the per-minute limit must still hold
            self.rl.admit("net.fetch", 2)
        self.clock.t = T0 + 61  # the clock has caught up: the window must open again
        self.rl.admit("net.fetch", 2)

    def test_a28_quiet_hours_clock_jump_journals_once_per_change(self):
        (self.folder / "policy.json").write_text(json.dumps(
            {"version": 1, "quiet_hours": {"start": "23:00", "end": "07:00", "timezone": "Europe/London"}}))
        journal = FakeJournal()
        clock = Clock(dt.datetime(2026, 12, 21, 22, 59, tzinfo=dt.timezone.utc).timestamp())
        engine = PolicyEngine(self.folder, journal, "u", clock=clock)
        states = []
        for t in ("22:59", "23:00", "23:30", "06:59", "07:00", "23:00", "12:00"):
            h, m = map(int, t.split(":"))
            day = 22 if (t == "06:59" or t == "07:00" or (t == "23:00" and len(states) > 3) or t == "12:00") else 21
            clock.t = dt.datetime(2026, 12, day, h, m, tzinfo=dt.timezone.utc).timestamp()
            states.append(engine.quiet_now())
        self.assertEqual(states, [False, True, True, True, False, True, False])
        self.assertEqual(len(journal.kinds("policy_quiet")), 4)

    def test_a28_dst_spring_forward_window(self):
        """London 2026-03-29: 01:00 GMT jumps to 02:00 BST. Window 00:30-01:30 local."""
        (self.folder / "policy.json").write_text(json.dumps(
            {"version": 1, "quiet_hours": {"start": "00:30", "end": "01:30", "timezone": "Europe/London"}}))
        engine = PolicyEngine(self.folder, FakeJournal(), "u", clock=self.clock)
        utc = lambda h, m: dt.datetime(2026, 3, 29, h, m, tzinfo=dt.timezone.utc).timestamp()
        got = []
        for h, m in ((0, 29), (0, 30), (0, 59), (1, 0), (1, 30)):
            self.clock.t = utc(h, m)
            got.append(engine.quiet_now())
        self.assertEqual(got, [False, True, True, False, False])  # 01:00 UTC is 02:00 BST, outside
