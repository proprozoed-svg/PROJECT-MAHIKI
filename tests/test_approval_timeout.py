"""A pending approval with no answer is denied by the server, and nothing runs (docs/API.md, Approvals)."""
import os
import unittest

from mahiki.approvals import approval_scope
from unittest import mock

from mahiki.approvals import DEFAULT_NO_ANSWER_S, ApprovalQueue, no_answer_seconds
import tests.keycheck_bypass  # noqa: F401  (approval logic tests; see the helper)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class NoAnswerTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.events = []
        self.q = ApprovalQueue(tiers={"fs.delete": 3}, clock=self.clock, no_answer_s=60,
                               on_event=lambda event, fields: self.events.append(event))

    def test_countdown_is_reported_and_then_the_request_is_denied(self):
        self.assertFalse(self.q.approver("t1", "fs.delete", {"path": "a.txt"}))  # asks, denied for now
        [req] = self.q.pending()
        self.assertEqual(self.q.seconds_left(req), 60)
        self.clock.now += 59
        self.assertEqual(self.q.seconds_left(req), 1)
        self.clock.now += 1
        self.assertEqual(self.q.pending(), [])  # no answer in time: gone from the list
        self.assertEqual(self.q.seconds_left(req), 0)
        self.assertIn("approval_expired", self.events)

    def test_a_late_approve_is_refused_and_nothing_runs(self):
        self.q.approver("t1", "fs.delete", {"path": "a.txt"})
        [req] = self.q.pending()
        self.clock.now += 60
        self.assertFalse(self.q.decide(req.id, True), "an expired request cannot be approved")
        self.assertFalse(self.q.approver("t1", "fs.delete", {"path": "a.txt"}),
                         "the same action is not allowed through by the expired request")

    def test_an_answer_in_time_still_works(self):
        with approval_scope("conv:c1"):  # approvals only match inside the conversation that asked (#47)
            self.q.approver("t1", "fs.delete", {"path": "a.txt"})
            [req] = self.q.pending()
            self.clock.now += 59
            self.assertTrue(self.q.decide(req.id, True))
            self.assertTrue(self.q.approver("t1", "fs.delete", {"path": "a.txt"}))

    def test_the_env_setting_is_read_and_bad_values_fall_back(self):
        with mock.patch.dict(os.environ, {"MAHIKI_APPROVAL_NO_ANSWER_S": "2"}):
            self.assertEqual(no_answer_seconds(), 2.0)
        with mock.patch.dict(os.environ, {"MAHIKI_APPROVAL_NO_ANSWER_S": "soon"}):
            self.assertEqual(no_answer_seconds(), DEFAULT_NO_ANSWER_S)
        with mock.patch.dict(os.environ, {"MAHIKI_APPROVAL_NO_ANSWER_S": "-5"}):
            self.assertEqual(no_answer_seconds(), DEFAULT_NO_ANSWER_S)


if __name__ == "__main__":
    unittest.main()
