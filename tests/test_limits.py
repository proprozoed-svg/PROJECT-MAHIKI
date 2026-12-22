"""Per-tool rate limits and the per-user daily cap on remote calls. Fake clock, no sleeping."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path

from mahiki import limits
from mahiki.gateway import Denied, ToolGateway
from mahiki.limits import LimitExceeded, RateLimits

START = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc).timestamp()


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.clock = Clock(START)
        self.limits = RateLimits(self.folder, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_per_minute_limit_then_refill(self):
        for _ in range(limits.DEFAULT_PER_MINUTE):
            self.limits.admit("fs.read", 0)
        with self.assertRaisesRegex(LimitExceeded, r"fs\.read allows 30 calls per minute. Try again in \d+s"):
            self.limits.admit("fs.read", 0)
        self.clock.now += 61
        self.limits.admit("fs.read", 0)  # the window has passed

    def test_each_tool_has_its_own_minute(self):
        for _ in range(limits.PER_TOOL_PER_MINUTE["net.fetch"]):
            self.limits.admit("net.fetch", 2)
        with self.assertRaisesRegex(LimitExceeded, "net.fetch allows 6 calls per minute"):
            self.limits.admit("net.fetch", 2)
        self.limits.admit("fs.read", 0)  # other tools are not held up

    def test_tier3_daily_limit_resets_at_utc_midnight(self):
        for _ in range(limits.TIER3_PER_DAY):
            self.limits.admit("shell.run", 3)
            self.clock.now += 61  # keep the per-minute limit out of the way
        with self.assertRaisesRegex(LimitExceeded, "irreversible tools allow 5 requests per day in total"):
            self.limits.admit("shell.run", 3)
        self.clock.now = START + 24 * 3600  # next UTC day, reached by a later run (a new instance)
        self.limits = RateLimits(self.folder, clock=self.clock)
        self.limits.admit("shell.run", 3)

    def test_daily_remote_cap_refuses_then_resets(self):
        for _ in range(limits.REMOTE_PER_DAY):
            self.limits.admit("net.fetch", 2)
            self.clock.now += 61
        with self.assertRaisesRegex(LimitExceeded, "Daily cap: 50 remote calls per day reached"):
            self.limits.admit("net.fetch", 2)
        self.clock.now = START + 24 * 3600  # a later run: a new instance, as after a restart
        self.limits = RateLimits(self.folder, clock=self.clock)
        self.limits.admit("net.fetch", 2)

    def test_counts_survive_a_new_instance_like_a_restart(self):
        for _ in range(limits.PER_TOOL_PER_MINUTE["net.fetch"]):
            self.limits.admit("net.fetch", 2)
        again = RateLimits(self.folder, clock=self.clock)
        with self.assertRaises(LimitExceeded):
            again.admit("net.fetch", 2)

    def test_refused_attempts_count_too(self):
        for _ in range(limits.PER_TOOL_PER_MINUTE["net.fetch"]):
            self.limits.admit("net.fetch", 2)
        for _ in range(3):
            with self.assertRaises(LimitExceeded):
                self.limits.admit("net.fetch", 2)
        self.clock.now += 30  # still inside the minute: a loop does not get a free pass
        with self.assertRaises(LimitExceeded):
            self.limits.admit("net.fetch", 2)

    def test_gateway_returns_a_clear_refusal(self):
        gw = ToolGateway(self.folder / "sb", limits=self.limits)
        for _ in range(limits.DEFAULT_PER_MINUTE):
            self.limits.admit("fs.read", 0)  # use up the minute through the same counter
        with self.assertRaisesRegex(Denied, "Rate limit: fs.read allows 30 calls per minute"):
            gw.call("t", "fs.read", {"path": "missing.txt"}, {"fs.read"})


if __name__ == "__main__":
    unittest.main()
