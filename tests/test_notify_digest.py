"""Family daily digest. Offline: FakeNotifier sends, no network.

Covers: off by default, one digest per person per day, parked until the recipient approves the exact text,
denial never sends, approval used once, failures give the approval back, scoping to each person's own tasks,
secret text hidden, length cap, Hindi text, and the daily schedule.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from mahiki.approvals import ApprovalQueue
from mahiki.background import BackgroundStore, validate_new_task
from mahiki.notify import FakeNotifier, NotifyConfig
from mahiki.notify_digest import MAX_DIGEST, build_digest
from mahiki.notify_store import DIGEST_TOOL, Contact, NotifyService

OWNER = "a" * 32
OTHER = "b" * 32
PHONE = "+919812345678"
OTHER_PHONE = "+919811111111"
NOON = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def finished_task(bg: BackgroundStore, owner: str, goal: str, state: str = "done") -> str:
    body = validate_new_task({"goal": goal, "steps": [{"tool": "fs.write", "args": {"path": "a.txt", "content": "x"}}],
                              "grants": ["fs.write"]})
    task_id = bg.create(owner, body)
    bg.finish(task_id, state, "all steps finished")
    return task_id


class DigestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clock = Clock(NOON)
        self.bg = BackgroundStore(self.root / "background.db", clock=self.clock)
        self.fake = FakeNotifier()
        self.queues: dict[str, ApprovalQueue] = {}
        self.notify = NotifyService(
            self.root, self.bg, clock=self.clock,
            config=NotifyConfig(enabled=True, adapters={"android_sms": self.fake}),
            approvals_for=self.approvals_for)
        self.notify.contacts.set(OWNER, Contact(phone=PHONE, channel="sms", enabled=True, digest=True,
                                                digest_hour=21))

    def approvals_for(self, user_id: str) -> ApprovalQueue:
        return self.queues.setdefault(user_id, ApprovalQueue(clock=self.clock))

    def digest_row(self, owner: str = OWNER) -> dict:
        rows = [r for r in self.notify.status(100) if r["owner"] == owner and r["state"] not in ("sent",)]
        return rows[0]

    def approve_all(self, owner: str = OWNER) -> None:
        for req in self.approvals_for(owner).pending():
            self.approvals_for(owner).decide(req.id, True)


class OffByDefault(DigestCase):
    def test_digest_is_off_until_turned_on_for_the_person(self) -> None:
        self.notify.contacts.set(OTHER, Contact(phone=OTHER_PHONE, channel="sms", enabled=True))
        finished_task(self.bg, OTHER, "Print the form")
        self.assertEqual(self.notify.queue_digest(OTHER), "digest_off")

    def test_notify_config_off_means_nothing_is_prepared(self) -> None:
        self.notify._fixed_config = NotifyConfig(enabled=False)
        finished_task(self.bg, OWNER, "Print the form")
        self.assertEqual(self.notify.queue_digest(OWNER), "off")
        self.assertEqual(self.notify.status(), [])


class ParkedUntilApproved(DigestCase):
    def test_prepared_digest_is_not_sent_by_itself(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.assertEqual(self.notify.queue_digest(OWNER), "queued")
        self.notify.flush()
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(self.digest_row()["state"], "awaiting_approval")

    def test_the_request_is_listed_then_one_approval_sends_once(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        pending = self.approvals_for(OWNER).pending()
        self.assertEqual([r.tool for r in pending], [DIGEST_TOOL])
        self.approve_all()
        self.notify.flush()
        self.assertEqual(len(self.fake.sent), 1)
        to, text = self.fake.sent[0]
        self.assertEqual(to, PHONE)
        self.assertIn("Print the school form", text)
        self.notify.flush()  # sent once, never again
        self.assertEqual(len(self.fake.sent), 1)

    def test_the_approval_is_spent_after_the_send(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        self.approve_all()
        self.notify.flush()
        statuses = [r.status for r in self.approvals_for(OWNER)._requests.values()]
        self.assertEqual(statuses, ["used"])

    def test_denial_never_sends(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        for req in self.approvals_for(OWNER).pending():
            self.approvals_for(OWNER).decide(req.id, False)
        self.notify.flush()
        self.notify.flush()
        self.assertEqual(self.fake.sent, [])
        row = self.notify.status()[0]
        self.assertEqual(row["state"], "failed")
        self.assertEqual(row["last_error"], "declined by the recipient")
        self.assertEqual(self.approvals_for(OWNER).pending(), [])  # a no does not ask again

    def test_an_unknown_delivery_is_not_resent_on_a_guess(self) -> None:
        self.fake.fail = ["transient"]
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        self.approve_all()
        self.notify.flush()
        self.clock.now += 3600
        self.notify.flush()
        self.notify.flush()
        self.assertEqual(self.fake.sent, [])  # the fake raised before recording: nothing resent either
        row = self.notify.status()[0]
        self.assertEqual(row["state"], "failed")
        self.assertIn("delivery unknown", row["last_error"])
        self.assertEqual([r.status for r in self.approvals_for(OWNER)._requests.values()], ["used"])

    def test_a_retry_after_a_late_reply_sends_one_copy_only(self) -> None:
        class Late(FakeNotifier):
            def send(self, to, text, lang="en"):
                self.sent.append((to, text))
                raise Transient("gateway or network unreachable")
        from mahiki.notify import Transient
        self.notify._fixed_config = NotifyConfig(enabled=True, adapters={"android_sms": Late()})
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        self.approve_all()
        for _ in range(8):
            self.notify.flush()
            self.clock.now += 1200
        self.assertEqual(len(self.notify.config().adapters["android_sms"].sent), 1)

    def test_a_changed_number_stops_the_digest(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        self.approve_all()
        self.notify.contacts.set(OWNER, Contact(phone="+919800000000", channel="sms", enabled=True, digest=True))
        self.notify.flush()
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(self.notify.status()[0]["last_error"], "number changed since the digest was prepared")

    def test_one_broken_settings_file_does_not_stop_others(self) -> None:
        self.notify.contacts.set(OTHER, Contact(phone=OTHER_PHONE, channel="sms", enabled=True, digest=True,
                                                digest_hour=0))
        finished_task(self.bg, OTHER, "Book the dentist")
        (self.root / "users" / OWNER / "notify_contact.json").write_text("{broken")
        self.assertEqual(self.notify.queue_due_digests(NOON), 1)

    def test_a_permanent_refusal_fails_the_row_and_keeps_the_approval_unspent(self) -> None:
        self.fake.fail = ["permanent"]
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.notify.flush()
        self.approve_all()
        self.notify.flush()
        self.assertEqual(self.notify.status()[0]["state"], "failed")
        self.assertEqual([r.status for r in self.approvals_for(OWNER)._requests.values()], ["approved"])

    def test_an_unapproved_digest_expires_after_72_hours(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.notify.queue_digest(OWNER)
        self.clock.now += 73 * 3600
        self.notify.flush()
        row = self.notify.status()[0]
        self.assertEqual(row["state"], "failed")
        self.assertEqual(self.fake.sent, [])


class OncePerDayAndSchedule(DigestCase):
    def test_one_digest_per_person_per_day(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.assertEqual(self.notify.queue_digest(OWNER), "queued")
        self.assertEqual(self.notify.queue_digest(OWNER), "duplicate")

    def test_nothing_finished_means_no_message_and_no_request(self) -> None:
        self.assertEqual(self.notify.queue_digest(OWNER), "skipped")
        self.notify.flush()
        self.assertEqual(self.approvals_for(OWNER).pending(), [])
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(self.notify.queue_digest(OWNER), "duplicate")

    def test_scheduled_after_the_digest_hour_only_once(self) -> None:
        finished_task(self.bg, OWNER, "Print the school form")
        self.clock.now = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.notify.queue_due_digests(), 0)  # 20:00 local, before 21:00
        self.clock.now = datetime(2026, 12, 21, 21, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.notify.queue_due_digests(), 1)
        self.assertEqual(self.notify.queue_due_digests(), 0)


class Scoping(DigestCase):
    def test_each_digest_holds_only_that_persons_tasks(self) -> None:
        self.notify.contacts.set(OTHER, Contact(phone=OTHER_PHONE, channel="sms", enabled=True, digest=True))
        finished_task(self.bg, OWNER, "Renew the bus pass")
        finished_task(self.bg, OTHER, "Book the dentist")
        self.notify.queue_digest(OWNER)
        self.notify.queue_digest(OTHER)
        owner_text = next(r for r in self.notify.status(100) if r["owner"] == OWNER)
        other_text = next(r for r in self.notify.status(100) if r["owner"] == OTHER)
        self.assertNotEqual(owner_text["id"], other_text["id"])
        self.notify.flush()  # lists each person's request in their own approvals
        self.approve_all(OWNER)
        self.approve_all(OTHER)
        self.notify.flush()
        texts = {to: text for to, text in self.fake.sent}
        self.assertIn("Renew the bus pass", texts[PHONE])
        self.assertNotIn("Book the dentist", texts[PHONE])
        self.assertIn("Book the dentist", texts[OTHER_PHONE])
        self.assertNotIn("Renew the bus pass", texts[OTHER_PHONE])

    def test_running_tasks_are_left_out(self) -> None:
        body = validate_new_task({"goal": "Still running", "steps": [{"tool": "fs.write",
                                  "args": {"path": "a.txt", "content": "x"}}], "grants": ["fs.write"]})
        self.bg.create(OWNER, body)
        self.assertEqual(self.notify.queue_digest(OWNER), "skipped")


class TextRules(unittest.TestCase):
    def test_credential_words_hide_the_whole_goal(self) -> None:
        from mahiki.notify_summary import clean
        for goal in ("my wifi password is hunter2", "set db_password=hunter2", "use access_token abc123",
                     "card PIN is 4321", "mpin 4321", "door passcode 4321", "pass\u200bword hunter2",
                     "password: hunter2"):
            value = clean(goal, 160)
            self.assertEqual(value, "[hidden]", goal)
        self.assertEqual(clean("Print the school form", 160), "Print the school form")
        self.assertEqual(clean("Open keyboard settings", 160), "Open keyboard settings")

    def test_secret_looking_goal_text_is_hidden(self) -> None:
        now = NOON
        views = [{"goal": "Log in with password: hunter2 now", "state": "done", "updated": now,
                  "steps_done": 1, "steps_total": 1}]
        text = build_digest(views, now)
        self.assertIn("[hidden]", text)
        self.assertNotIn("hunter2", text)

    def test_text_is_capped_and_counts_the_rest(self) -> None:
        views = [{"goal": "Task number %d with a fairly long goal text" % i, "state": "done", "updated": NOON,
                  "steps_done": 2, "steps_total": 2} for i in range(40)]
        text = build_digest(views, NOON)
        self.assertLessEqual(len(text), MAX_DIGEST)
        self.assertIn("And ", text)
        self.assertIn(" more.", text)

    def test_old_and_unfinished_tasks_are_left_out(self) -> None:
        views = [{"goal": "Old", "state": "done", "updated": NOON - 25 * 3600, "steps_done": 1, "steps_total": 1},
                 {"goal": "Running", "state": "running", "updated": NOON, "steps_done": 0, "steps_total": 1}]
        self.assertIsNone(build_digest(views, NOON))

    def test_hindi_text_uses_hindi_wording(self) -> None:
        views = [{"goal": "फॉर्म छापें", "state": "done", "updated": NOON, "steps_done": 1, "steps_total": 1}]
        text = build_digest(views, NOON, lang="hi", when="21 Dec")
        self.assertIn("MAHIKI दैनिक सार", text)


if __name__ == "__main__":
    unittest.main()
