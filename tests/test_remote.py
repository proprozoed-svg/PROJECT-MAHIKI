"""Cloud route behind the egress allow-list, DNS pinning, and the daily token cap. No real network."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki import limits, remote
from mahiki.adapters import ClaudeAdapter, ModelError
from mahiki.egress import EgressDenied, EgressPolicy, _PinnedHTTPS, edit_hosts
from mahiki.limits import LimitExceeded, RateLimits
from mahiki.remote import RemoteGate

PUBLIC = "93.184.216.34"
LOOPBACK = "127.0.0.1"
API = "api.anthropic.com"
START = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc).timestamp()


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class FakeCloud:
    """Fake resolver and transport. Replies are (status, json-able dict) pairs, one per call."""

    def __init__(self, replies=None, answers=None):
        self.replies = list(replies or [])
        self.answers = list(answers or [[PUBLIC]])
        self.sent = []
        self.resolved = 0

    def resolver(self, host):
        self.resolved += 1
        return self.answers[min(self.resolved - 1, len(self.answers) - 1)]

    def transport(self, url, method, body, limit, pin_ip=None, headers=None):
        self.sent.append({"url": url, "pin": pin_ip, "body": body, "headers": headers})
        status, reply = self.replies.pop(0) if self.replies else (200, default_reply())
        raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        return status, None, raw


def default_reply(text="hi there", input_tokens=40, output_tokens=30):
    return {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}}


class PinningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        edit_hosts(self.folder, add="api.example.com")

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_returns_the_public_address_it_verified(self):
        policy = EgressPolicy(self.folder, resolver=lambda h: [PUBLIC])
        self.assertEqual(policy.check("https://api.example.com/x"), ("api.example.com", PUBLIC))

    def test_connection_dials_the_checked_address_and_resolves_once(self):
        # The name first resolves to a public address (checked), then to loopback (a rebinding attack).
        answers = iter([[PUBLIC], [LOOPBACK]])
        resolved = []
        policy = EgressPolicy(self.folder, resolver=lambda h: (resolved.append(h), next(answers))[1])
        dialled = []

        def fake_connect(address, timeout=None, **kwargs):
            dialled.append(address)
            raise OSError("stop here: no network in tests")

        with mock.patch("mahiki.egress.socket.create_connection", side_effect=fake_connect):
            with self.assertRaises(EgressDenied):
                policy.fetch({"url": "https://api.example.com/x"}, lambda rec: None)
        self.assertEqual(dialled, [(PUBLIC, 443)], "the connection must go to the checked address")
        self.assertEqual(resolved, ["api.example.com"], "the name is looked up once, not again for the connect")

    def test_tls_verifies_the_name_while_dialling_the_pinned_address(self):
        conn = _PinnedHTTPS("api.example.com", PUBLIC)
        conn._context = mock.MagicMock()
        raw = mock.MagicMock()
        with mock.patch("mahiki.egress.socket.create_connection", return_value=raw) as create:
            conn.connect()
        create.assert_called_once_with((PUBLIC, 443), conn.timeout)
        conn._context.wrap_socket.assert_called_once_with(raw, server_hostname="api.example.com")


class CloudRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.adapter = ClaudeAdapter(model="claude-test", api_key="k_testkey_0000000000000000")

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_user_in_scope_means_no_network(self):
        with mock.patch("mahiki.egress.socket.create_connection") as create:
            with self.assertRaisesRegex(ModelError, "no signed-in user"):
                self.adapter.complete("sys", "hello", 50)
        create.assert_not_called()

    def test_empty_allow_list_refuses_the_cloud_call(self):
        gate = RemoteGate(self.folder, cloud=True)  # the owner has turned cloud on; the list is still empty
        with remote.scope(self.folder, gate=gate):  # no allow-list file: every host is refused
            with mock.patch("mahiki.egress.socket.create_connection") as create:
                with self.assertRaisesRegex(ModelError, "not on the allow-list"):
                    self.adapter.complete("sys", "hello", 50)
        create.assert_not_called()

    def test_cloud_call_scrubs_prompt_uses_pinned_address_and_counts_tokens(self):
        edit_hosts(self.folder, add=API)
        cloud = FakeCloud()
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport))
        with remote.scope(self.folder, gate=gate):
            text = self.adapter.complete("be brief", "my wifi password is hunter2 please help", 50)
        self.assertEqual(text, "hi there")
        sent = cloud.sent[0]
        self.assertEqual(sent["pin"], PUBLIC)
        self.assertNotIn("hunter2", sent["body"].decode())
        payload = json.loads(sent["body"])  # still valid JSON after the scrub
        self.assertIn("[redacted]", payload["messages"][0]["content"])
        self.assertEqual(limits.RateLimits(self.folder).tokens_used_today(), 70)

    def test_cloud_audit_has_host_and_sizes_but_no_prompt(self):
        edit_hosts(self.folder, add=API)
        cloud = FakeCloud()
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport))
        with remote.scope(self.folder, gate=gate):
            self.adapter.complete("sys", "PROMPT-SECRET-TEXT-XYZ", 50)
        audit = (self.folder / "audit.jsonl").read_text()
        self.assertIn('"tool": "model.cloud"', audit)
        self.assertIn(f'"host": "{API}"', audit)
        self.assertNotIn("PROMPT-SECRET-TEXT-XYZ", audit)
        self.assertNotIn("k_testkey", audit, "the key must never be logged")

    def test_refused_cloud_call_is_audited_without_content(self):
        cloud = FakeCloud()
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport))
        with remote.scope(self.folder, gate=gate):
            with self.assertRaises(ModelError):
                self.adapter.complete("sys", "CONTENT-THAT-MUST-NOT-LOG", 50)
        audit = (self.folder / "audit.jsonl").read_text()
        self.assertIn("deny: host is not on the allow-list", audit)
        self.assertNotIn("CONTENT-THAT-MUST-NOT-LOG", audit)
        self.assertEqual(cloud.sent, [])

    def test_non_200_reply_is_refused_without_echoing_the_body(self):
        edit_hosts(self.folder, add=API)
        cloud = FakeCloud(replies=[(401, {"error": "bad key k_testkey_0000000000000000"})])
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport))
        with remote.scope(self.folder, gate=gate):
            with self.assertRaisesRegex(ModelError, "HTTP 401") as ctx:
                self.adapter.complete("sys", "hello", 50)
        self.assertNotIn("k_testkey", str(ctx.exception))


class TokenCapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        edit_hosts(self.folder, add=API)
        self.adapter = ClaudeAdapter(model="claude-test", api_key="k_testkey_0000000000000000")
        self.clock = Clock(START)

    def tearDown(self):
        self.tmp.cleanup()

    def test_cap_refuses_before_the_network_and_resets_next_day(self):
        cloud = FakeCloud(replies=[(200, default_reply(input_tokens=40, output_tokens=30))])
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport),
                          clock=self.clock)
        with mock.patch("mahiki.limits.TOKENS_PER_DAY", 100):
            with remote.scope(self.folder, gate=gate):
                self.assertEqual(self.adapter.complete("s", "hi", 20), "hi there")  # 70 tokens used
                with self.assertRaisesRegex(ModelError, "Daily token cap: 100 tokens per day"):
                    self.adapter.complete("s", "hi again", 50)  # projected past the cap: refused
                self.assertEqual(len(cloud.sent), 1, "a refused call never reaches the network")
                self.clock.now = START + 24 * 3600  # next UTC day
                self.assertEqual(self.adapter.complete("s", "hi", 20), "hi there")
        self.assertEqual(len(cloud.sent), 2)

    def test_spend_reserve_and_settle_directly(self):
        rl = RateLimits(self.folder, clock=self.clock)
        with mock.patch("mahiki.limits.TOKENS_PER_DAY", 50):
            res = rl.spend_admit(40)
            with self.assertRaises(LimitExceeded):
                rl.spend_admit(20)  # 40 is reserved, so 20 more would pass the cap of 50
            rl.spend_settle(res, 25)  # the call really used 25
            rl.spend_admit(20)  # now 45 used, so 20 more is over the cap, but 5 more is fine
        self.assertEqual(rl.tokens_used_today(), 45)  # 25 settled + 20 reserved

    def test_reply_without_usage_counts_the_estimate(self):
        cloud = FakeCloud(replies=[(200, {"content": [{"type": "text", "text": "ok"}]})])
        gate = RemoteGate(self.folder, cloud=True, policy=EgressPolicy(self.folder, resolver=cloud.resolver, transport=cloud.transport),
                          clock=self.clock)
        with remote.scope(self.folder, gate=gate):
            self.adapter.complete("s", "hi", 20)
        self.assertGreaterEqual(RateLimits(self.folder, clock=self.clock).tokens_used_today(), 20)


if __name__ == "__main__":
    unittest.main()
