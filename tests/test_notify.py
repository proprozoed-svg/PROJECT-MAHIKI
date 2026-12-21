"""Family alerts. All offline: FakeNotifier for sends, and urlopen is mocked for the adapter request shapes.

Covers: off by default, owner-only config, HTTPS required, secrets kept out of errors, retry vs refuse,
quiet hours, rate limits, the durable outbox, redaction, per-user isolation, and the audit log (no values).
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from mahiki import notify_store
from mahiki.background import BackgroundStore, validate_new_task
from mahiki.gateway import Denied
from mahiki.notify import (
    AndroidSmsGateway, ConfigError, FakeNotifier, NotifyConfig, Permanent, Transient,
    TwilioSms, WhatsAppCloudApi, load_config,
)
from mahiki.notify_store import Contact, ContactError, NotifyService, _egress_hook, quiet_until
from mahiki.notify_summary import summary_for

OWNER = "a" * 32
OTHER = "b" * 32
PHONE = "+919812345678"
NOON_2026_12_21 = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp()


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
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def make_env(tmp: str, fake: FakeNotifier | None = None, clock: Clock | None = None,
             per_user: int = 6, total: int = 30):
    root = Path(tmp)
    clock = clock or Clock(NOON_2026_12_21)
    bg = BackgroundStore(root / "background.db", clock=clock)
    fake = fake or FakeNotifier()
    config = NotifyConfig(enabled=True, adapters={"android_sms": fake},
                          per_user_per_hour=per_user, total_per_hour=total)
    notify = NotifyService(root, bg, clock=clock, config=config)
    bg.on_finish = notify.on_task_finished
    notify.contacts.set(OWNER, Contact(phone=PHONE, channel="sms", enabled=True))
    return root, bg, notify, fake, clock


def finished_task(bg: BackgroundStore, owner: str = OWNER, goal: str = "Print the school form") -> str:
    body = validate_new_task({"goal": goal, "steps": [{"tool": "fs.write", "args": {"path": "a.txt", "content": "x"}}],
                              "grants": ["fs.write"]})
    task_id = bg.create(owner, body)
    bg.finish(task_id, "done", "all steps finished")
    return task_id


class OffByDefault(unittest.TestCase):
    def test_no_config_file_means_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            notify = NotifyService(tmp, BackgroundStore(Path(tmp) / "bg.db"))
            notify.contacts.set(OWNER, Contact(phone=PHONE, enabled=True))
            self.assertEqual(notify.enqueue(OWNER, "x", "test", "hi"), "off")
            self.assertFalse(notify.config().enabled)

    def test_enabled_false_means_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notify.json"
            path.write_text(json.dumps({"enabled": False, "android_sms": {"enabled": True, "base_url": "https://x.example",
                                                                          "username": "u", "password": "p"}}))
            os.chmod(path, 0o600)
            self.assertFalse(load_config(path).enabled)


@unittest.skipUnless(os.name == "posix", "file modes are checked on POSIX only")
class ConfigFile(unittest.TestCase):
    def test_loose_permissions_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notify.json"
            path.write_text(json.dumps({"enabled": True}))
            os.chmod(path, 0o644)
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_owner_only_file_loads_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notify.json"
            path.write_text(json.dumps({"enabled": True, "limits": {"per_user_per_hour": 3},
                                        "android_sms": {"enabled": True, "base_url": "https://gw.example:8443",
                                                        "username": "u", "password": "p"}}))
            os.chmod(path, 0o600)
            config = load_config(path)
            self.assertIsNotNone(config.adapter_for("sms"))
            self.assertIsNone(config.adapter_for("whatsapp"))
            self.assertEqual(config.per_user_per_hour, 3)
            self.assertEqual(config.allowed_hosts(), frozenset({"gw.example"}))

    def test_bad_limit_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notify.json"
            path.write_text(json.dumps({"enabled": True, "limits": {"total_per_hour": 0}}))
            os.chmod(path, 0o600)
            with self.assertRaises(ConfigError):
                load_config(path)


class AdapterSettings(unittest.TestCase):
    def test_android_gateway_needs_https_unless_allowed(self) -> None:
        with self.assertRaises(ConfigError):
            AndroidSmsGateway("http://192.168.1.20:8080", "u", "p")
        gw = AndroidSmsGateway("http://192.168.1.20:8080", "u", "p", allow_plain_http=True)
        self.assertEqual(gw.host, "192.168.1.20")

    def test_twilio_and_whatsapp_validate_fields(self) -> None:
        with self.assertRaises(ConfigError):
            TwilioSms("not-a-sid", "t", "+14155550100")
        with self.assertRaises(ConfigError):
            WhatsAppCloudApi("12345", "tok", "Bad Name!")


class AdapterRequests(unittest.TestCase):
    def test_android_request_shape_and_auth(self) -> None:
        gw = AndroidSmsGateway("https://gw.example", "family", "pw-123")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"id":"m1"}')) as opened:
            self.assertEqual(gw.send(PHONE, "Printed the form."), "m1")
        req = opened.call_args.args[0]
        self.assertEqual(req.full_url, "https://gw.example/message")
        self.assertEqual(req.get_header("Authorization"),
                         "Basic " + base64.b64encode(b"family:pw-123").decode())
        self.assertEqual(json.loads(req.data), {"message": "Printed the form.", "phoneNumbers": [PHONE]})

    def test_twilio_request_shape(self) -> None:
        sid = "AC" + "a" * 32
        tw = TwilioSms(sid, "tok", "+14155550100")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"sid":"SM1"}')) as opened:
            self.assertEqual(tw.send(PHONE, "Done"), "SM1")
        req = opened.call_args.args[0]
        self.assertEqual(req.full_url, f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json")
        self.assertIn(b"To=%2B919812345678", req.data)

    def test_whatsapp_uses_template_only(self) -> None:
        wa = WhatsAppCloudApi("123456789", "tok", "mahiki_update", language="en")
        with mock.patch("urllib.request.urlopen", return_value=Reply(b'{"messages":[{"id":"wamid.1"}]}')) as opened:
            self.assertEqual(wa.send(PHONE, "Line one\n\nline two"), "wamid.1")
        req = opened.call_args.args[0]
        self.assertEqual(req.full_url, "https://graph.facebook.com/v21.0/123456789/messages")
        body = json.loads(req.data)
        self.assertEqual(body["type"], "template")
        self.assertEqual(body["to"], "919812345678")
        self.assertEqual(body["template"]["name"], "mahiki_update")
        self.assertEqual(body["template"]["components"][0]["parameters"][0]["text"], "Line one line two")

    def test_http_errors_split_into_retry_and_refuse(self) -> None:
        gw = AndroidSmsGateway("https://gw.example", "u", "p")
        cases = [(429, Transient), (503, Transient), (400, Permanent), (401, Permanent)]
        for code, expected in cases:
            err = urllib.error.HTTPError("https://gw.example/message", code, "x", {}, None)
            with mock.patch("urllib.request.urlopen", side_effect=err):
                with self.assertRaises(expected):
                    gw.send(PHONE, "hi")

    def test_network_loss_is_transient_and_hides_the_host_and_password(self) -> None:
        gw = AndroidSmsGateway("https://gw.example", "family", "pw-very-secret")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("gw.example refused")):
            with self.assertRaises(Transient) as ctx:
                gw.send(PHONE, "hi")
        text = str(ctx.exception)
        self.assertNotIn("gw.example", text)
        self.assertNotIn("pw-very-secret", text)
        self.assertNotIn(PHONE, text)


class Summary(unittest.TestCase):
    def view(self, **extra) -> dict:
        base = {"goal": "Print the school form", "state": "done", "detail": "all steps finished",
                "steps_done": 2, "steps_total": 2, "updated": NOON_2026_12_21, "dry_run": False,
                "results": [{"value": "secret window title"}]}
        base.update(extra)
        return base

    def test_plain_short_summary_with_local_time(self) -> None:
        text = summary_for(self.view(), 330)  # India
        self.assertIn("'Print the school form' is finished.", text)
        self.assertIn("Steps 2 of 2.", text)
        self.assertIn("21 Dec 17:30 local time", text)

    def test_results_are_never_included(self) -> None:
        self.assertNotIn("secret window title", summary_for(self.view(), 0))

    def test_secrets_numbers_and_emails_are_hidden(self) -> None:
        text = summary_for(self.view(goal="Pay bill, token abcdef1234567890ABCDEF and card 4111 1111 1111 1111 mail me a@b.com"), 0)
        self.assertNotIn("abcdef1234567890ABCDEF", text)
        self.assertNotIn("4111 1111", text)
        self.assertNotIn("a@b.com", text)
        self.assertIn("[hidden]", text)

    def test_unfinished_task_gets_no_message(self) -> None:
        self.assertIsNone(summary_for(self.view(state="needs_approval"), 0))

    def test_dry_run_says_nothing_changed(self) -> None:
        self.assertIn("dry run", summary_for(self.view(dry_run=True), 0))


class Flow(unittest.TestCase):
    def test_finished_task_is_queued_sent_and_text_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp)
            finished_task(bg)
            self.assertEqual(notify.flush(), {"sent": 1, "deferred": 0, "retry": 0, "failed": 0})
            self.assertEqual(fake.sent[0][0], PHONE)
            self.assertIn("is finished", fake.sent[0][1])
            row = notify.status()[0]
            self.assertEqual(row["state"], "sent")
            raw = notify.db.execute("SELECT body, to_number FROM outbox").fetchone()
            self.assertEqual((raw["body"], raw["to_number"]), ("", ""))

    def test_audit_log_has_argument_names_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp)
            finished_task(bg)
            notify.flush()
            audit = (root / "notify" / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("notify.send", audit)
            self.assertNotIn(PHONE, audit)
            self.assertNotIn("Print the school form", audit)

    def test_offline_retries_with_backoff_then_sends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock(NOON_2026_12_21)
            fake = FakeNotifier(fail=["transient"])
            root, bg, notify, _, _ = make_env(tmp, fake=fake, clock=clock)
            finished_task(bg)
            self.assertEqual(notify.flush()["retry"], 1)  # first retry waits 120 s (60 * 2 after one try)
            self.assertEqual(notify.flush(), {"sent": 0, "deferred": 0, "retry": 0, "failed": 0})  # not due yet
            clock.now += 61
            self.assertEqual(notify.flush()["sent"], 0)  # still early at +61 s
            clock.now += 61
            self.assertEqual(notify.flush()["sent"], 1)
            self.assertEqual(len(fake.sent), 1)

    def test_permanent_refusal_is_not_retried(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, _, clock = make_env(tmp, fake=FakeNotifier(fail=["permanent"]))
            finished_task(bg)
            self.assertEqual(notify.flush()["failed"], 1)
            self.assertEqual(notify.status()[0]["state"], "failed")

    def test_quiet_hours_defer_until_morning(self) -> None:
        clock = Clock(datetime(2026, 12, 21, 23, 0, tzinfo=timezone.utc).timestamp())
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp, clock=clock)
            notify.contacts.set(OWNER, Contact(phone=PHONE, enabled=True, quiet_start="22:00", quiet_end="07:00"))
            finished_task(bg)
            self.assertEqual(notify.flush()["deferred"], 1)
            self.assertEqual(fake.sent, [])
            clock.now = datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc).timestamp()
            self.assertEqual(notify.flush()["sent"], 1)

    def test_quiet_window_math(self) -> None:
        night = Contact(phone=PHONE, enabled=True, quiet_start="22:00", quiet_end="07:00", utc_offset_min=330)
        # 16:00 UTC is 21:30 in India: still day. 17:00 UTC is 22:30: quiet until 07:00 local = 01:30 UTC.
        self.assertIsNone(quiet_until(night, datetime(2026, 12, 21, 16, 0, tzinfo=timezone.utc).timestamp()))
        until = quiet_until(night, datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(until, datetime(2026, 12, 22, 1, 30, tzinfo=timezone.utc).timestamp())

    def test_rate_limit_defers_then_releases(self) -> None:
        clock = Clock(NOON_2026_12_21)
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp, clock=clock, per_user=1)
            finished_task(bg, goal="First")
            finished_task(bg, goal="Second")
            self.assertEqual(notify.flush(), {"sent": 1, "deferred": 1, "retry": 0, "failed": 0})
            clock.now += 600
            self.assertEqual(notify.flush()["sent"], 0)  # still inside the hour
            clock.now += 3600
            self.assertEqual(notify.flush()["sent"], 1)
            self.assertEqual(len(fake.sent), 2)

    def test_same_dedupe_is_queued_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, _, _ = make_env(tmp)
            self.assertEqual(notify.enqueue(OWNER, "k1", "test", "hi"), "queued")
            self.assertEqual(notify.enqueue(OWNER, "k1", "test", "hi"), "duplicate")
            self.assertEqual(len(notify.status()), 1)

    def test_queue_cap_per_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, _, _ = make_env(tmp)
            with mock.patch.object(notify_store, "MAX_QUEUED_PER_USER", 1):
                self.assertEqual(notify.enqueue(OWNER, "a", "test", "hi"), "queued")
                self.assertEqual(notify.enqueue(OWNER, "b", "test", "hi"), "full")

    def test_old_messages_expire(self) -> None:
        clock = Clock(NOON_2026_12_21)
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp, fake=FakeNotifier(fail=["transient"]), clock=clock)
            finished_task(bg)
            notify.flush()
            clock.now += 73 * 3600
            notify.flush()
            row = notify.status()[0]
            self.assertEqual(row["state"], "failed")
            self.assertIn("expired", notify.db.execute("SELECT last_error FROM outbox").fetchone()[0])

    def test_no_contact_or_no_channel_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, _, _ = make_env(tmp)
            self.assertEqual(notify.enqueue(OTHER, "x", "test", "hi"), "no_contact")
            notify.contacts.set(OTHER, Contact(phone="+14155550100", channel="whatsapp", enabled=True))
            self.assertEqual(notify.enqueue(OTHER, "y", "test", "hi"), "no_adapter")

    def test_cancel_and_kill_switch_also_queue_a_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp)
            body = validate_new_task({"goal": "Long job", "steps": [{"tool": "fs.write", "args": {"path": "a", "content": "x"}}],
                                      "grants": ["fs.write"]})
            task_id = bg.create(OWNER, body)
            self.assertTrue(bg.cancel(OWNER, task_id))
            self.assertEqual(len(notify.status()), 1)
            self.assertIn("cancelled", notify.db.execute("SELECT dedupe FROM outbox").fetchone()[0])
            other = bg.create(OWNER, body)
            bg.set_kill(True, "test")
            self.assertEqual(len(notify.status()), 2)
            self.assertIsNotNone(bg.get(OWNER, other))

    def test_other_users_task_never_reaches_this_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, fake, _ = make_env(tmp)
            task_b = finished_task(bg, owner=OTHER, goal="Other family's secret")
            notify.on_task_finished(OWNER, task_b)  # wrong owner: the store answers as if it does not exist
            self.assertEqual(notify.status(), [])
            notify.contacts.set(OTHER, Contact(phone="+14155550100", enabled=True))
            notify.flush()
            self.assertEqual(fake.sent, [])  # OTHER's alert, if any, went to OTHER's phone and nothing else

    def test_egress_hook_allows_only_listed_hosts(self) -> None:
        hook = _egress_hook(frozenset({"gw.example"}))
        self.assertIsNone(hook("t", "notify.send", {"host": "gw.example"}))
        self.assertIn("allow-list", hook("t", "notify.send", {"host": "evil.example"}))

    def test_contacts_are_validated_and_saved_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, bg, notify, _, _ = make_env(tmp)
            with self.assertRaises(ContactError):
                notify.contacts.set(OTHER, Contact(phone="98123 45678"))
            with self.assertRaises(ContactError):
                notify.contacts.set(OTHER, Contact(enabled=True))  # on, but no phone
            with self.assertRaises(ContactError):
                notify.contacts.set(OTHER, Contact(phone=PHONE, language="hi"))
            notify.contacts.set(OTHER, Contact(phone=PHONE, enabled=True, utc_offset_min=330))
            self.assertEqual(notify.contacts.get(OTHER).utc_offset_min, 330)
            if os.name == "posix":
                path = root / "users" / OTHER / "notify_contact.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
