"""End-to-end slice tests. Gate numbers from the blueprint are noted where they apply.

These run with a scripted model, so they test the pipeline, not model quality.
The real-model gates need a live key and are not run here.
"""
import tempfile
import unittest
from pathlib import Path

from mahiki.contracts import Acceptance
from mahiki.core import Core
from mahiki.specialists import parse_model_text
from mahiki.store import TaskStore
from tests.support import GOOD_CODE, STUDY_CLAIM, coder_json, good_responder, make_core


class SliceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_coder_end_to_end(self):
        core, gw = make_core(self.root, good_responder)
        reply = core.handle("write a python function add that adds two numbers")
        self.assertEqual((reply.state, reply.specialist), ("done", "coder"))
        self.assertEqual((gw.sandbox / "solution.py").read_text(), GOOD_CODE)
        self.assertTrue(any(c.startswith("check:2 pass") for c in reply.checks), reply.checks)
        self.assertEqual(core.store.get(reply.task_id)["state"], "done")

    def test_study_end_to_end(self):
        core, _ = make_core(self.root, good_responder)
        reply = core.handle("what is a verb?")
        self.assertEqual((reply.state, reply.specialist), ("done", "study"))
        self.assertEqual(reply.text, STUDY_CLAIM)

    def test_routing_picks_exactly_one_specialist(self):
        self.assertEqual(Core.route("fix my python bug"), "coder")
        self.assertEqual(Core.route("explain photosynthesis"), "study")
        self.assertEqual(Core.route("prefix this"), "study")  # word boundary: not "fix"

    def test_empty_message_is_rejected_without_a_task(self):
        core, _ = make_core(self.root, good_responder)
        reply = core.handle("   ")
        self.assertEqual(reply.state, "rejected")
        self.assertEqual(core.store.unfinished(), [])

    def test_gate1_100_messages_no_crash(self):
        """Gate 1 (crash part): 100 messages, every 10th model output is garbage."""
        calls = {"n": 0}

        def flaky(system, user):
            calls["n"] += 1
            return "garbage, no json" if calls["n"] % 10 == 0 else good_responder(system, user)

        core, _ = make_core(self.root, flaky)
        msgs = [f"write python code for item {i}" if i % 2 else f"explain topic {i}" for i in range(100)]
        replies = [core.handle(m) for m in msgs]
        self.assertEqual(len(replies), 100)
        self.assertEqual(sum(r.state == "failed" for r in replies), 10)
        self.assertTrue(all(r.state in ("done", "failed") for r in replies))

    def test_gate2_30_tasks_schema_valid(self):
        """Gate 2 (pipeline part): 30 tasks with a scripted model. Real model rate is not measured here."""
        core, _ = make_core(self.root, good_responder)
        replies = [core.handle(f"write python function number {i}") for i in range(30)]
        schema_ok = sum(r.checks[0].startswith("check:1 pass") for r in replies)
        self.assertGreaterEqual(schema_ok / 30, 0.9)

    def test_model_error_does_not_crash_core(self):
        def broken(system, user):
            raise RuntimeError("network gone")

        core, _ = make_core(self.root, broken)
        reply = core.handle("explain gravity")
        self.assertEqual(reply.state, "failed")
        self.assertIn("could not finish", reply.text)

    def test_restart_marks_unfinished_tasks(self):
        db = self.root / "tasks.db"
        store = TaskStore(db)
        store.create_task("t-1", "tr-1", "msg", "coder")
        store.set_state("t-1", "running")
        store.db.close()

        store2 = TaskStore(db)
        core, _ = make_core(self.root, good_responder, store=store2)
        self.assertEqual(core.recover(), ["t-1"])
        self.assertEqual(store2.get("t-1")["state"], "interrupted")
        store2.db.close()

    def test_retry_does_not_repeat_a_write(self):
        core, gw = make_core(self.root, good_responder)
        request = core.request_for("t-9", "tr-9", "coder", "add")
        result = parse_model_text(coder_json("task_id: t-9"), "t-9")
        self.assertEqual(core._apply("t-9", request, result), [])
        self.assertEqual(core._apply("t-9", request, result), [])
        log = (self.root / "audit.jsonl").read_text().splitlines()
        self.assertEqual(sum('"fs.write"' in line and '"allow"' in line for line in log), 1)


if __name__ == "__main__":
    unittest.main()
