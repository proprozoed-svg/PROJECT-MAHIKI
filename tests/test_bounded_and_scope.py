"""#47 and #25: a chat approval only works in its own conversation; a hung open is stopped at its deadline."""
import os
import sys
import time
import unittest

from mahiki.approvals import ApprovalQueue, approval_scope
from mahiki.desktop import DesktopUnavailable, run_bounded


@unittest.skipUnless(hasattr(os, "fork"), "needs fork to stop a child process")
class BoundedOpen(unittest.TestCase):
    def test_a_value_comes_back(self):
        self.assertEqual(run_bounded(lambda: "Calc", 5), "Calc")

    def test_an_error_is_raised_to_the_caller(self):
        def bad():
            raise ValueError("no such program")
        with self.assertRaises(DesktopUnavailable):
            run_bounded(bad, 5)

    def test_a_hang_is_stopped_at_the_deadline(self):
        started = time.monotonic()
        with self.assertRaises(DesktopUnavailable):
            run_bounded(lambda: time.sleep(30), 0.5)
        self.assertLess(time.monotonic() - started, 10)

    def test_a_late_side_effect_never_reaches_the_parent(self):
        seen = []

        def slow():
            time.sleep(2)
            seen.append("late")  # happens in the child only

        with self.assertRaises(DesktopUnavailable):
            run_bounded(slow, 0.3)
        time.sleep(2.2)
        self.assertEqual(seen, [])


class ConversationScope(unittest.TestCase):
    def test_approval_is_used_once_in_its_own_conversation(self):
        q = ApprovalQueue()
        args = {"path": "important.txt"}
        with approval_scope("conv:A"):
            q.approver("turn-1", "fs.delete", args)
            q.decide(q.pending()[0].id, True)
            self.assertTrue(q.approver("turn-2", "fs.delete", args))  # approve-then-retry in the same conversation

    def test_other_conversation_cannot_use_it(self):
        q = ApprovalQueue()
        args = {"path": "important.txt"}
        with approval_scope("conv:A"):
            q.approver("turn-1", "fs.delete", args)
            q.decide(q.pending()[0].id, True)
        with approval_scope("conv:B"):
            self.assertFalse(q.approver("turn-9", "fs.delete", args))

    def test_unscoped_approval_never_matches(self):
        q = ApprovalQueue()
        args = {"path": "important.txt"}
        q.approver("task-A", "fs.delete", args)
        q.decide(q.pending()[0].id, True)
        self.assertFalse(q.approver("task-B", "fs.delete", args))


if __name__ == "__main__":
    unittest.main()
