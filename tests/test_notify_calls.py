"""Family alerts: urgent voice calls, Hindi and English text, and the background hooks that raise
urgent events. All offline: fakes, and urlopen is mocked for the request shapes."""
from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from mahiki import notify_store
from mahiki.background import BackgroundStore, validate_new_task
from mahiki.notify import (
    AndroidCallGateway, ConfigError, FakeNotifier, NotifyConfig, Permanent, TwilioVoice, WhatsAppCloudApi,
)
from mahiki.notify_store import Contact, NotifyService
from mahiki.notify_summary import summary_for
from mahiki.notify_templates import text_for

OWNER = "a" * 32
PHONE = "+919812345678"
NOON = 1797857600.0  # 2026-12-21 12:00 UTC, any fixed time works


class Reply:
    def __init__(self, body: bytes = b"{}") -> None:
        self.body = body

    def read(self, n: int = -1) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def env(tmp: str, calls: FakeNotifier | None = None, texts: FakeNotifier | None = None,
        contact: Contact | None = None, clock: Clock | None = None, calls_per_hour: int = 3):
    root = Path(tmp)
    clock = clock or Clock(NOON)
    bg = BackgroundStore(root / "background.db", clock=clock)
    adapters = {"android_sms": texts or FakeNotifier()}
    if calls is not None:
        adapters["android_call"] = calls
    config = NotifyConfig(enabled=True, adapters=adapters, calls_per_user_per_hour=calls_per_hour)
    notify = NotifyService(root, bg, clock=clock, config=config)
    bg.on_finish = notify.on_task_finished
    bg.on_urgent = notify.on_urgent_event
    notify.contacts.set(OWNER, contact or Contact(phone=PHONE, enabled=True, call_enabled=True))
    return root, bg, notify, clock


class CallsOffByDefault(unittest.TestCase):
    def test_contact_default_has_no_calls(self) -> None:
        self.assertFalse(Contact().call_enabled)

    def test_urgent_event_is_refused_when_calls_are_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            _, bg, notify, _ = env(tmp, calls=calls, contact=Contact(phone=PHONE, enabled=True))
            self.assertEqual(notify.urgent(OWNER, "kill_switch", "k1"), "no_call")
            self.assertEqual(notify.status(), [])

    def test_no_call_adapter_configured_means_no_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, bg, notify, _ = env(tmp, calls=None)
            self.assertEqual(notify.urgent(OWNER, "kill_switch", "k1"), "no_adapter")


class UrgentEvents(unittest.TestCase):
    def test_unknown_kind_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, _, notify, _ = env(tmp, calls=FakeNotifier(channel="call"))
            with self.assertRaises(ValueError):
                notify.urgent(OWNER, "task_summary", "x")

    def test_approval_request_makes_one_call_and_is_deduped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            _, bg, notify, clock = env(tmp, calls=calls)
            body = validate_new_task({"goal": "Open the printer app",
                                      "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}],
                                      "grants": ["fs.write"]})
            task_id = bg.create(OWNER, body)
            with bg._lock:  # the worker moves a task to running; this test sets that state directly
                bg.db.execute("UPDATE bg_tasks SET state = 'running' WHERE id = ?", (task_id,))
                bg.db.commit()
            bg.request_approval(task_id, "fs.write", {"path": "a", "content": "x"}, "fp1")
            bg.request_approval(task_id, "fs.write", {"path": "a", "content": "x"}, "fp1")  # no longer running: no change
            rows = [r for r in notify.status() if r["channel"] == "call"]
            self.assertEqual(len(rows), 1)

    def test_kill_switch_calls_each_owner_with_an_active_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            _, bg, notify, _ = env(tmp, calls=calls)
            body = validate_new_task({"goal": "Sort files",
                                      "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}],
                                      "grants": ["fs.write"]})
            bg.create(OWNER, body)
            bg.set_kill(True, "local command line")
            calls_queued = [r for r in notify.status() if r["channel"] == "call"]
            self.assertEqual(len(calls_queued), 1)

    def test_urgent_call_sends_in_language_of_contact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            _, _, notify, _ = env(tmp, calls=calls, contact=Contact(phone=PHONE, enabled=True, call_enabled=True,
                                                                  language="hi"))
            notify.urgent(OWNER, "credit_low", "c1")
            notify.flush()
            self.assertEqual(calls.langs, ["hi"])
            self.assertIn("बैलेंस", calls.sent[0][1])

    def test_calls_have_their_own_hourly_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            _, _, notify, clock = env(tmp, calls=calls, calls_per_hour=1)
            notify.urgent(OWNER, "kill_switch", "a")
            notify.urgent(OWNER, "kill_switch", "b")
            self.assertEqual(notify.flush()["sent"], 1)
            clock.now += 600
            self.assertEqual(notify.flush()["sent"], 0)  # deferred: one call per hour
            clock.now += 3600
            self.assertEqual(notify.flush()["sent"], 1)

    def test_urgent_calls_ignore_quiet_hours_by_default(self) -> None:
        import datetime as dt
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            night = dt.datetime(2026, 12, 21, 23, 0, tzinfo=dt.timezone.utc).timestamp()
            _, _, notify, _ = env(tmp, calls=calls, clock=Clock(night))
            notify.contacts.set(OWNER, Contact(phone=PHONE, enabled=True, call_enabled=True,
                                               quiet_start="22:00", quiet_end="07:00"))
            notify.urgent(OWNER, "kill_switch", "night")
            self.assertEqual(notify.flush()["sent"], 1)

    def test_calls_respect_quiet_when_the_switch_is_on(self) -> None:
        import datetime as dt
        with tempfile.TemporaryDirectory() as tmp:
            calls = FakeNotifier(channel="call")
            night = dt.datetime(2026, 12, 21, 23, 0, tzinfo=dt.timezone.utc).timestamp()
            _, _, notify, _ = env(tmp, calls=calls, clock=Clock(night))
            notify.contacts.set(OWNER, Contact(phone=PHONE, enabled=True, call_enabled=True,
                                               quiet_start="22:00", quiet_end="07:00", calls_respect_quiet=True))
            notify.urgent(OWNER, "kill_switch", "night")
            self.assertEqual(notify.flush()["deferred"], 1)
            self.assertEqual(calls.sent, [])

    def test_credit_low_has_a_trigger_but_nothing_calls_it_yet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, _, notify, _ = env(tmp, calls=FakeNotifier(channel="call"))
            self.assertEqual(notify.urgent(OWNER, "credit_low", "x"), "queued")


class Languages(unittest.TestCase):
    def test_english_and_hindi_summaries(self) -> None:
        view = {"goal": "Print the form", "state": "done", "detail": "", "steps_done": 1, "steps_total": 1,
                "updated": NOON, "dry_run": False}
        en = summary_for(view, 330, "en")
        hi = summary_for(view, 330, "hi")
        self.assertIn("is finished", en)
        self.assertIn("पूरा हो गया", hi)
        self.assertNotEqual(en, hi)

    def test_unknown_language_falls_back_to_english(self) -> None:
        self.assertEqual(text_for("fr", "test"), text_for("en", "test"))

    def test_contact_language_is_checked(self) -> None:
        with self.assertRaises(Exception):
            Contact(phone=PHONE, language="fr").check()
        Contact(phone=PHONE, language="hi").check()

    def test_text_is_stored_with_the_contact_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            texts = FakeNotifier()
            _, _, notify, _ = env(tmp, texts=texts, contact=Contact(phone=PHONE, enabled=True, language="hi"))
            notify.enqueue(OWNER, "t1", "test", text_for("hi", "test"))
            notify.flush()
            self.assertEqual(texts.langs, ["hi"])


class AdapterShapes(unittest.TestCase):
    def test_android_call_contract(self) -> None:
        gw = AndroidCallGateway("https://phone.example", "family", "pw")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"id":"c1"}')) as opened:
            self.assertEqual(gw.send(PHONE, "Hello", "hi"), "c1")
        req = opened.call_args.args[0]
        self.assertEqual(req.full_url, "https://phone.example/call")
        self.assertEqual(json.loads(req.data), {"phoneNumber": PHONE, "text": "Hello", "language": "hi"})

    def test_twilio_voice_escapes_text_and_sets_language(self) -> None:
        sid = "AC" + "b" * 32
        tw = TwilioVoice(sid, "tok", "+14155550100")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"sid":"CA1"}')) as opened:
            self.assertEqual(tw.send(PHONE, "Cash & <carry> 'on'", "hi"), "CA1")
        form = urllib.parse.parse_qs(opened.call_args.args[0].data.decode())
        twiml = form["Twiml"][0]
        self.assertIn('<Say language="hi-IN">', twiml)
        self.assertIn("Cash &amp; &lt;carry&gt; 'on'", twiml)
        self.assertNotIn("<carry>", twiml)
        self.assertTrue(opened.call_args.args[0].full_url.endswith("/Accounts/" + sid + "/Calls.json"))

    def test_android_call_needs_https(self) -> None:
        with self.assertRaises(ConfigError):
            AndroidCallGateway("http://192.168.1.9:8080", "u", "p")

    def test_whatsapp_hindi_needs_its_own_template(self) -> None:
        wa = WhatsAppCloudApi("123456", "tok", "mahiki_update")
        with self.assertRaises(Permanent):
            wa.send(PHONE, "नमस्ते", "hi")
        wa_hi = WhatsAppCloudApi("123456", "tok", "mahiki_update", template_hi="mahiki_update_hi")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"messages":[{"id":"w"}]}')) as opened:
            wa_hi.send(PHONE, "नमस्ते", "hi")
        self.assertEqual(json.loads(opened.call_args.args[0].data)["template"]["name"], "mahiki_update_hi")


if __name__ == "__main__":
    unittest.main()
