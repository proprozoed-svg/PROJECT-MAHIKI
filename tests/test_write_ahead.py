"""The log line comes before the action, and an action whose line cannot be written does not run."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki import chainlog
from mahiki.adapters import ScriptedModel
from mahiki.backup import load_key
from mahiki.chainlog import ChainBroken
from mahiki.egress import EgressPolicy
from mahiki.gateway import ToolGateway
from mahiki.journal import JournalError
from mahiki.notify import FakeNotifier, Transient
from mahiki.service import Service
from tests.support import good_responder
from tests.test_notify_calls import OWNER, env

EVERY = frozenset({"fs.read", "fs.write", "fs.delete", "payment.intent"})


def damage(path: Path) -> None:
    path.write_text("\n".join(path.read_text().splitlines()[:-1]) + "\n")


class GatewayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.paid, self.released = Path(tmp.name), [], []
        self.gate = ToolGateway(self.root / "sandbox", audit_path=self.root / "audit.jsonl", approver=lambda *a: True,
                                handlers={"payment.intent": self.pay}, on_release=lambda *a: self.released.append(a))
        self.call("fs.write", path="a.txt", content="x")

    def pay(self, args):
        self.paid.append(self.decisions()[-1])
        return "ok"

    def call(self, tool, **args):
        return self.gate.call("t", tool, args, EVERY)

    def decisions(self):
        return [json.loads(line)["decision"] for line in (self.root / "audit.jsonl").read_text().splitlines()]

    def test_the_attempt_is_on_disk_when_the_action_runs(self):
        self.call("payment.intent", amount=1)
        self.assertEqual(self.paid, ["attempt"])
        self.assertEqual(self.decisions()[-2:], ["attempt", "allow"])

    def test_nothing_runs_on_a_damaged_log_and_the_approval_is_not_spent(self):
        damage(self.root / "audit.jsonl")
        for tool, args in (("fs.write", {"path": "b.txt", "content": "x"}), ("fs.delete", {"path": "a.txt"}),
                           ("payment.intent", {"amount": 1}), ("fs.read", {"path": "a.txt"})):
            with self.subTest(tool), self.assertRaises(ChainBroken):
                self.call(tool, **args)
        self.assertEqual([p.name for p in (self.root / "sandbox").iterdir()], ["a.txt"])
        self.assertEqual(self.paid, [])
        self.assertEqual(len(self.released), 2)  # the delete and the payment

    def test_a_log_that_breaks_during_the_action_does_not_invite_a_second_payment(self):
        real = self.pay

        def pay(args):
            real(args)
            damage(self.root / "audit.jsonl")
            return "paid"
        self.gate._handlers["payment.intent"] = pay
        self.assertEqual(self.call("payment.intent", amount=1), "paid")
        with self.assertRaises(ChainBroken):
            self.call("payment.intent", amount=1)
        self.assertEqual(len(self.paid), 1)


class EgressTests(unittest.TestCase):
    def test_nothing_leaves_the_machine_without_an_attempt_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent = []
            policy = EgressPolicy(Path(tmp), transport=lambda *a: sent.append(a) or (200, "", b"{}"))

            def broken(record):
                raise ChainBroken("no")
            with mock.patch.object(policy, "check", lambda url, open_web=False: ("example.org", "192.0.2.1")):
                with self.assertRaises(ChainBroken):
                    policy.request("https://example.org/", "POST", b"x", {}, broken)
                self.assertEqual(sent, [])
                seen = []
                policy.request("https://example.org/", "POST", b"x", {}, seen.append)
            self.assertEqual([r["decision"] for r in seen], ["attempt", "allow"])


class ServiceDeleteTests(unittest.TestCase):
    def test_a_delete_that_cannot_be_logged_does_not_happen(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(Path(tmp) / "home", ScriptedModel(good_responder), journal_key=load_key(None, create=True))
            try:
                svc.create_user("Ana")
                user = svc.find_user("Ana")
                cid = svc.new_conversation(user)["id"]
                svc.new_conversation(user)
                with svc.workspaces.locked(user.id) as ws:
                    fact = ws.memory.write("tea at four", source="user", author="user").id
                folder = svc.workspaces.root / user.id
                damage(folder / "journal.jsonl")
                for delete in (lambda: svc.delete_conversation(user, cid), lambda: svc.forget(user, fact)):
                    with self.assertRaises(JournalError):
                        delete()
                self.assertIsNotNone(svc.get_conversation(user, cid))
                self.assertEqual(len(svc.facts(user)), 1)
                damage(svc.auth_journal.path)
                with self.assertRaises(JournalError):
                    svc.delete_user("Ana", "Ana")
                self.assertTrue(folder.is_dir())
                self.assertFalse(svc.users.is_deleting(user.id))
            finally:
                svc.close()


class SenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.texts = Path(tmp.name), FakeNotifier()
        _, _, self.notify, self.clock = env(tmp.name, texts=self.texts)
        self.addCleanup(self.notify.stop)

    def queue(self, name, kind="task_summary"):
        return self.notify.enqueue(OWNER, name, kind, name)

    def passes(self, minutes, step=0.5):
        for _ in range(int(minutes / step)):
            self.notify.flush()
            self.clock.now += 60 * step

    def test_a_damaged_alert_log_pauses_the_sender_and_says_so_once(self):
        told = []
        self.notify.on_pause = told.append
        self.queue("a"), self.queue("b")
        self.notify.flush()
        log = next(self.root.rglob("notify/audit.jsonl"))
        whole = log.read_text()
        damage(log)
        self.queue("c")
        self.passes(20)
        self.assertEqual([t for _, t in self.texts.sent], ["a", "b"])
        self.assertEqual(len(told), 1)
        self.assertTrue(self.notify.paused)
        log.write_text(whole)
        self.passes(6)
        self.assertEqual([t for _, t in self.texts.sent], ["a", "b", "c"])
        self.assertEqual(self.notify.paused, "")

    def test_a_sender_that_never_answers_reaches_the_phone_three_times_at_most(self):
        tries = []

        def send(to, text, lang="en"):
            tries.append(text)
            raise Transient("no answer", maybe_sent=True)
        self.texts.send = send
        self.queue("a")
        self.passes(180, step=1)
        self.assertEqual(len(tries), 3)

    def test_a_sender_with_an_unknown_error_does_not_repeat_for_long(self):
        self.texts.send = mock.Mock(side_effect=OSError("lost"))
        self.queue("a")
        self.passes(180, step=1)
        self.assertEqual(self.texts.send.call_count, 3)

    def test_an_outage_before_an_unsure_answer_does_not_cost_the_retries(self):
        self.texts.send = mock.Mock(side_effect=[Transient("offline")] * 5 + [Transient("504", maybe_sent=True)] * 2 + ["id"])
        self.queue("a")
        self.passes(600, step=5)
        self.assertEqual(self.notify.status()[0]["state"], "sent")

    def test_an_offline_phone_does_not_use_up_the_limit(self):
        self.texts.fail = ["transient"] * 5
        self.queue("a")
        self.passes(70, step=1)
        self.assertEqual(len(self.texts.sent), 1)

    def test_a_text_cut_off_while_sending_is_not_sent_again_after_a_restart(self):
        self.texts.send = mock.Mock(side_effect=KeyboardInterrupt)
        self.queue("a")
        with self.assertRaises(KeyboardInterrupt):
            self.notify.flush()
        from mahiki.notify_store import NotifyService
        again = NotifyService(self.notify.root, self.notify.background, clock=self.clock, config=self.notify.config())
        self.addCleanup(again.stop)
        self.assertEqual(again.flush()["sent"], 0)
        self.assertEqual(again.status()[0]["state"], "failed")

    def test_security_alerts_go_first_have_room_and_have_a_limit(self):
        for n in range(8):
            self.queue(f"t{n}")
        for n in range(5):
            self.queue(f"attack{n}", "security_alert")
        self.notify.flush()
        sent = [t for _, t in self.texts.sent]
        self.assertEqual(sent[:3], ["attack0", "attack1", "attack2"])
        self.assertEqual((len([t for t in sent if t.startswith("attack")]), len(sent)), (3, 9))


if __name__ == "__main__":
    unittest.main()
