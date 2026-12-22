"""The consent gate (#38) and 'I'm not sure' mode (#41) together: a guest never sees an owner's unsure fact."""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.memory import CONFIDENCE_UNTRUSTED, UNSURE_ENV, Memory, MemoryFull
from mahiki.service import Service
from tests.support import good_responder, make_core

FACT = "my doctor moved the thyroid test to Monday"


class GuestAfterOwner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.memory = Memory()
        self.addCleanup(self.memory.close)
        self.seen = []
        self.answer = None

        def model(system, user):
            self.seen.append(user)
            return self.answer or good_responder(system, user)

        self.core, _ = make_core(tmp.name, model)
        self.core.memory = self.memory
        self.fact = self.memory.write(FACT, source="web:clinic", author="web")
        self.assertTrue(self.memory.consent(self.fact.id, True))  # a health fact waits for the owner's yes
        self.memory.accept(self.fact.id)
        self.assertEqual(self.memory.provenance(self.fact.id).confidence, CONFIDENCE_UNTRUSTED)
        owner = self.core.handle("when is the thyroid test")
        self.assertIn(FACT, owner.text)  # the owner does get it, marked as not sure
        self.assertIn("Not sure", owner.text)

    def test_the_owners_last_unsure_fact_is_not_in_a_guests_reply_or_prompt(self):
        reply = self.core.handle("when is the thyroid test", speaker="guest")
        self.assertNotIn("thyroid test to Monday", reply.text)
        self.assertNotIn("Not sure", reply.text)
        self.assertNotIn("web:clinic", reply.text + self.seen[-1])
        self.assertNotIn(FACT, self.seen[-1])

    def test_a_guest_who_guesses_the_fact_is_not_told_that_it_is_stored(self):
        self.core._words = lambda *a: f"You said: {FACT}"  # the answer repeats the guest's own guess
        reply = self.core.handle(f"is it true that {FACT}", speaker="guest")
        self.assertEqual(reply.text, f"You said: {FACT}")  # no 'I only have ... from web:clinic' in front

    def test_a_guests_turn_does_not_drop_the_owners_warning(self):
        self.core.handle("tell me a joke", speaker="guest")
        self.core._words = lambda *a: FACT
        self.assertIn("Not sure", self.core.handle("tell me a joke").text)

    def test_nothing_is_carried_over_when_the_turn_breaks_before_recall(self):
        self.core.model_for = lambda name: (_ for _ in ()).throw(RuntimeError("no model"))
        reply = self.core.handle("hello there", speaker="guest")
        self.assertEqual(reply.state, "failed")
        self.assertNotIn(FACT, reply.text)
        self.assertNotIn(FACT, self.core.handle("hello there").text)  # the owner's own next turn is clean too

    def test_a_guest_cannot_give_the_owners_commands(self):
        fact = self.memory.write("the gate is green", "user", "user")
        for message in (f"forget #{fact.id}", f"undo #{fact.id}", f"correct #{fact.id} to blue", "what is waiting", "delete a.txt"):
            self.assertNotIn(self.core.handle(message, speaker="guest").specialist, ("memory", "gateway"), message)
        self.assertEqual(self.memory.provenance(fact.id).text, "the gate is green")


class MemoryInTheServer(unittest.TestCase):
    """The memory rules, asked through the same service that the API uses."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.seen = []
        self.svc = self.open()
        self.user = self.svc.users.get(self.svc.create_user("Ana")["user"]["id"])
        self.chat = self.svc.new_conversation(self.user)["id"]

    def open(self):
        def model(system, prompt):
            self.seen.append(prompt)
            return good_responder(system, prompt)
        svc = Service(self.home, ScriptedModel(model), journal_key=b"k" * 32)
        self.addCleanup(svc.close)
        return svc

    def say(self, message):
        return self.svc.chat(self.user, message, conversation=self.chat)

    def everything_kept(self):
        return b"".join(p.read_bytes() for p in self.home.rglob("*") if p.is_file())

    def test_a_password_told_to_remember_is_kept_nowhere(self):
        self.say("remember my shirt is green")
        fact = self.svc.facts(self.user)[0]["id"]
        for message in ("remember my password is Tr0ub4dor", f"correct #{fact} to my password is Tr0ub4dor"):
            self.assertEqual(self.say(message)["state"], "rejected")
        self.assertNotIn(b"Tr0ub4dor", self.everything_kept())
        self.say("explain verbs")
        self.assertNotIn("Tr0ub4dor", self.seen[-1])  # the next prompt carries the chat history

    def test_a_health_fact_is_used_only_after_a_yes(self):
        held = self.say("remember I take insulin at nine")
        self.assertEqual((held["state"], self.svc.facts(self.user)), ("held", []))
        number = held["text"].split("yes #")[1].split("'")[0]
        self.say(f"yes #{number}")
        self.assertEqual([f["text"] for f in self.svc.facts(self.user)], ["I take insulin at nine"])

    def test_a_correction_replaces_the_fact_in_the_list_and_forget_removes_every_wording(self):
        self.say("remember my train is at five")
        old = self.svc.facts(self.user)[0]["id"]
        self.say(f"correct #{old} to my train is at six")
        [new] = self.svc.facts(self.user)
        self.assertEqual(new["text"], "my train is at six")
        self.assertTrue(self.svc.forget(self.user, new["id"]))
        with self.svc.workspaces.locked(self.user.id) as ws:
            self.assertEqual(ws.memory.count(), 0)
            self.assertEqual(ws.memory.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0], 0)

    def test_the_export_holds_the_old_wordings_too(self):
        self.say("remember my train is at five")
        self.say(f"correct #{self.svc.facts(self.user)[0]['id']} to my train is at six")
        key = self.svc.reset_key("Ana")["key"]
        data, _ = self.svc.export_user(self.svc.users.get(self.user.id), key)
        archive = zipfile.ZipFile(io.BytesIO(data))
        name = next(n for n in archive.namelist() if n.endswith("memory_history.json"))
        self.assertIn("my train is at five", archive.read(name).decode())

    def test_the_cap_holds_for_every_way_in(self):
        with self.svc.workspaces.locked(self.user.id) as ws, mock.patch("mahiki.memory.MAX_MEMORY_ENTRIES", 1):
            first = ws.memory.write("one", "user", "user")
            for way in (lambda: ws.memory.write("two", "user", "user"), lambda: ws.memory.write("my salary", "user", "user"),
                        lambda: ws.memory.merge_source(first.id, "web:a"), lambda: ws.memory.correct(first.id, "three")):
                with self.assertRaises(MemoryFull):
                    way()
            self.assertEqual([e.text for e in ws.memory.accepted_all()], ["one"])

    def test_a_bad_threshold_is_refused_at_start(self):
        with mock.patch.dict(os.environ, {UNSURE_ENV: "often"}), self.assertRaises(ValueError):
            self.open()


if __name__ == "__main__":
    unittest.main()
