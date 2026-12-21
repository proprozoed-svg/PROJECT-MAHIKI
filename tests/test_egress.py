"""Egress allow-list for net.fetch. No real network: the resolver and the transport are fakes."""
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.egress import EgressDenied, EgressPolicy, MAX_REDIRECTS, edit_hosts
from mahiki.gateway import Denied, ToolGateway

PUBLIC = "93.184.216.34"
PLAN = {"api.example.com": [PUBLIC], "b.example.com": [PUBLIC], "lan.example.com": ["10.0.0.5"],
        "loop.example.com": ["127.0.0.1"], "mapped.example.com": ["::ffff:127.0.0.1"]}


class FakeNet:
    def __init__(self, replies=None):
        self.calls = []
        self.pins = []
        self.replies = list(replies or [])

    def resolver(self, host):
        if host not in PLAN:
            raise OSError("no such host")
        return PLAN[host]

    def transport(self, url, method, body, limit, pin_ip=None, headers=None):
        self.calls.append((url, method, body))
        self.pins.append(pin_ip)
        if self.replies:
            return self.replies.pop(0)
        return 200, None, b'{"ok": true}'


class EgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.net = FakeNet()
        self.policy = EgressPolicy(self.folder, resolver=self.net.resolver, transport=self.net.transport)
        self.records = []

    def tearDown(self):
        self.tmp.cleanup()

    def allow(self, *hosts):
        for host in hosts:
            edit_hosts(self.folder, add=host)

    def fetch(self, args):
        return self.policy.fetch(args, self.records.append)

    def assertRefused(self, args, reason=None):
        with self.assertRaises(EgressDenied) as ctx:
            self.fetch(args)
        if reason:
            self.assertIn(reason, str(ctx.exception))
        self.assertTrue(self.records[-1]["decision"].startswith("deny"))

    def test_empty_list_refuses_everything(self):
        self.assertRefused({"url": "https://api.example.com/x"}, "not on the allow-list")
        self.assertEqual(self.net.calls, [], "a refused call must never reach the transport")

    def test_allowed_host_is_called_and_logged_without_content(self):
        self.allow("api.example.com")
        out = self.fetch({"url": "https://api.example.com/v1/items?page=2", "method": "POST", "body": "hello there"})
        self.assertEqual(out["status"], 200)
        self.assertEqual(self.net.calls, [("https://api.example.com/v1/items?page=2", "POST", b"hello there")])
        rec = self.records[-1]
        self.assertEqual(rec, {"decision": "allow", "host": "api.example.com", "bytes_out": 11,
                               "bytes_in": len(b'{"ok": true}'), "scrubbed": 0})

    def test_blocked_host_is_refused(self):
        self.allow("api.example.com")
        self.assertRefused({"url": "https://evil.example.net/x"}, "not on the allow-list")
        self.assertEqual(self.net.calls, [])

    def test_host_name_tricks_are_refused(self):
        self.allow("api.example.com")
        self.assertRefused({"url": "https://api.example.com.evil.net/x"}, "not on the allow-list")
        self.assertRefused({"url": "https://evil.net@api.example.com/x"}, "user info")
        self.assertRefused({"url": "https://api.example.com:8443/x"}, "default https port")
        self.assertRefused({"url": "http://api.example.com/x"}, "only https")
        self.assertRefused({"url": f"https://{PUBLIC}/x"}, "not a plain host name")
        self.assertRefused({"url": "https://*.example.com/x"}, "not a plain host name")

    def test_trailing_dot_and_case_are_the_same_host(self):
        self.allow("api.example.com")
        self.fetch({"url": "https://API.example.com./x"})
        self.assertEqual(len(self.net.calls), 1)

    def test_listed_name_that_resolves_to_a_private_address_is_refused(self):
        self.allow("lan.example.com", "loop.example.com", "mapped.example.com")
        self.assertRefused({"url": "https://lan.example.com/x"}, "private or local")
        self.assertEqual(self.net.calls, [], "a private address is never connected")
        self.assertRefused({"url": "https://loop.example.com/x"}, "private or local")
        self.assertRefused({"url": "https://mapped.example.com/x"}, "private or local")

    def test_unresolvable_host_is_refused(self):
        self.allow("gone.example.com")
        self.assertRefused({"url": "https://gone.example.com/x"}, "did not resolve")

    def test_redirect_to_a_blocked_host_is_refused_on_the_hop(self):
        self.allow("api.example.com")
        self.net.replies = [(302, "https://evil.example.net/steal", b"")]
        self.assertRefused({"url": "https://api.example.com/start"}, "not on the allow-list")
        self.assertEqual(len(self.net.calls), 1, "the blocked hop is never requested")

    def test_redirect_to_an_allowed_host_is_followed_and_checked(self):
        self.allow("api.example.com", "b.example.com")
        self.net.replies = [(301, "https://b.example.com/next", b""), (200, None, b"done")]
        out = self.fetch({"url": "https://api.example.com/start"})
        self.assertEqual(out["body"], "done")
        self.assertEqual([c[0] for c in self.net.calls], ["https://api.example.com/start", "https://b.example.com/next"])

    def test_redirect_to_a_private_address_on_an_allowed_name_is_refused(self):
        self.allow("api.example.com", "lan.example.com")
        self.net.replies = [(302, "https://lan.example.com/admin", b"")]
        with self.assertRaises(EgressDenied):
            self.fetch({"url": "https://api.example.com/start"})
        self.assertEqual(len(self.net.calls), 1)

    def test_redirect_loop_stops(self):
        self.allow("api.example.com")
        self.net.replies = [(302, "https://api.example.com/again", b"")] * (MAX_REDIRECTS + 1)
        with self.assertRaises(EgressDenied) as ctx:
            self.fetch({"url": "https://api.example.com/start"})
        self.assertIn("too many redirects", str(ctx.exception))
        self.assertEqual(len(self.net.calls), MAX_REDIRECTS + 1)

    def test_secrets_are_scrubbed_from_the_body_before_it_leaves(self):
        self.allow("api.example.com")
        self.fetch({"url": "https://api.example.com/x", "method": "POST",
                    "body": "my wifi password is hunter2 and key k_abcdefghijklmnopqrstu"})
        sent = self.net.calls[0][2].decode("utf-8")
        self.assertNotIn("hunter2", sent)
        self.assertNotIn("k_abcdefghijklmnopqrstu", sent)
        self.assertEqual(self.records[-1]["scrubbed"], 1)

    def test_secret_in_url_is_refused(self):
        self.allow("api.example.com")
        self.assertRefused({"url": "https://api.example.com/x?token=abcdefghijklmnop"}, "secret-looking")

    def test_bad_arguments_are_refused(self):
        self.allow("api.example.com")
        self.assertRefused({"url": "https://api.example.com/x", "headers": {"x": "y"}}, "unknown")
        self.assertRefused({"url": "https://api.example.com/x", "method": "PUT"}, "method")
        self.assertRefused({"url": "https://api.example.com/x", "body": "hi"}, "GET takes no body")
        self.assertRefused({"url": 5}, "bad URL")

    def test_missing_or_broken_list_file_means_empty(self):
        (self.folder / "egress.json").write_text("{not json")
        self.assertRefused({"url": "https://api.example.com/x"}, "not on the allow-list")

    def test_list_rejects_non_host_entries(self):
        (self.folder / "egress.json").write_text(json.dumps({"hosts": ["https://api.example.com", "*.example.com", "api.example.com"]}))
        edit_hosts(self.folder)  # rewrites the file with only valid entries
        self.assertEqual(json.loads((self.folder / "egress.json").read_text())["hosts"], ["api.example.com"])


class GatewayEgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.net = FakeNet()
        self.policy = EgressPolicy(self.root, resolver=self.net.resolver, transport=self.net.transport)
        self.gw = ToolGateway(self.root / "sandbox", audit_path=self.root / "audit.jsonl", egress=self.policy)

    def tearDown(self):
        self.tmp.cleanup()

    def test_net_fetch_without_a_policy_is_not_enabled(self):
        gw = ToolGateway(self.root / "sb2", audit_path=self.root / "a2.jsonl")
        with self.assertRaisesRegex(Denied, "not enabled"):
            gw.call("t1", "net.fetch", {"url": "https://api.example.com/x"}, {"net.fetch"})

    def test_task_allow_list_still_applies(self):
        edit_hosts(self.root, add="api.example.com")
        with self.assertRaisesRegex(Denied, "allow-list"):
            self.gw.call("t1", "net.fetch", {"url": "https://api.example.com/x"}, set())

    def test_gateway_refuses_empty_list_and_logs_host_only(self):
        with self.assertRaisesRegex(Denied, "egress: host is not on the allow-list"):
            self.gw.call("t1", "net.fetch", {"url": "https://api.example.com/private-path"}, {"net.fetch"})
        self.assertEqual(self.net.calls, [])

    def test_audit_has_host_and_sizes_but_no_content(self):
        edit_hosts(self.root, add="api.example.com")
        self.gw.call("t1", "net.fetch",
                     {"url": "https://api.example.com/secret-path", "method": "POST", "body": "TOP-SECRET-BODY-TEXT"},
                     {"net.fetch"})
        text = (self.root / "audit.jsonl").read_text()
        self.assertIn('"host": "api.example.com"', text)
        self.assertIn('"bytes_out": 20', text)
        self.assertNotIn("TOP-SECRET-BODY-TEXT", text)
        self.assertNotIn("secret-path", text)


if __name__ == "__main__":
    unittest.main()
