"""web.browse: auto-approved plain GET of public https pages, with the same address checks as net.fetch."""
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.egress import EgressDenied, EgressPolicy
from mahiki.gateway import Denied, ToolGateway

PUBLIC = "93.184.216.34"
PRIVATE = "10.0.0.5"


class FakeTransport:
    """Records every hop. Replies are scripted per URL; default is a 200 with a short body."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def __call__(self, url, method, body, limit, pin_ip, headers=None):
        self.calls.append({"url": url, "method": method, "body": body, "pin": pin_ip, "headers": dict(headers or {})})
        return self.replies.get(url, (200, None, b"<html>hello</html>"))


class BrowseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)  # no egress.json: the owner's host list is empty
        self.transport = FakeTransport()
        self.resolved = {"news.example": [PUBLIC], "lan.example": [PRIVATE], "mixed.example": [PUBLIC, PRIVATE]}
        self.policy = EgressPolicy(self.folder, resolver=lambda h: self.resolved.get(h, []),
                                   transport=self.transport)
        self.audit = []

    def tearDown(self):
        self.tmp.cleanup()

    def browse(self, args):
        return self.policy.browse(args, self.audit.append)

    def test_public_page_on_a_host_not_on_the_list_is_fetched_with_no_headers(self):
        out = self.browse({"url": "https://news.example/today"})
        self.assertEqual(out["status"], 200)
        self.assertIn("hello", out["body"])
        self.assertEqual(self.transport.calls[0]["method"], "GET")
        self.assertEqual(self.transport.calls[0]["headers"], {})
        self.assertIsNone(self.transport.calls[0]["body"])
        self.assertEqual(self.transport.calls[0]["pin"], PUBLIC)
        self.assertEqual(self.audit[-1]["decision"], "allow")

    def test_private_or_mixed_resolution_is_refused(self):
        for url in ("https://lan.example/", "https://mixed.example/"):
            with self.assertRaises(EgressDenied):
                self.browse({"url": url})
        self.assertEqual(self.transport.calls, [])

    def test_only_https_on_the_default_port(self):
        for url in ("http://news.example/", "https://news.example:8443/", "https://user@news.example/"):
            with self.assertRaises(EgressDenied, msg=url):
                self.browse({"url": url})

    def test_only_a_url_argument_is_accepted(self):
        for args in ({"url": "https://news.example/", "method": "POST"},
                     {"url": "https://news.example/", "headers": {"Authorization": "x"}},
                     {"url": "https://news.example/", "body": "x"}):
            with self.assertRaises(EgressDenied):
                self.browse(args)

    def test_secret_looking_url_is_refused(self):
        with self.assertRaises(EgressDenied):
            self.browse({"url": "https://news.example/?token=ghp_" + "a" * 36})

    def test_redirect_to_a_private_host_is_refused_at_that_hop(self):
        self.transport.replies["https://news.example/go"] = (302, "https://lan.example/secret", b"")
        with self.assertRaises(EgressDenied):
            self.browse({"url": "https://news.example/go"})
        self.assertEqual(len(self.transport.calls), 1)  # the private hop is never dialled

    def test_redirect_between_public_hosts_is_followed_as_get(self):
        self.resolved["other.example"] = [PUBLIC]
        self.transport.replies["https://news.example/a"] = (301, "https://other.example/b", b"")
        out = self.browse({"url": "https://news.example/a"})
        self.assertEqual(out["status"], 200)
        self.assertEqual([c["url"] for c in self.transport.calls],
                         ["https://news.example/a", "https://other.example/b"])
        self.assertTrue(all(c["method"] == "GET" and c["headers"] == {} for c in self.transport.calls))


class BrowseGatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.transport = FakeTransport()
        self.policy = EgressPolicy(root / "folder", resolver=lambda h: [PUBLIC], transport=self.transport)
        self.gw = ToolGateway(root / "sandbox", audit_path=root / "audit.jsonl", egress=self.policy,
                              approver=lambda *a: False)  # no approver answer: anything asking is refused
        self.allowed = frozenset({"web.browse", "net.fetch"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_browse_needs_no_approval(self):
        out = self.gw.call("t1", "web.browse", {"url": "https://news.example/"}, self.allowed)
        self.assertEqual(out["status"], 200)

    def test_net_fetch_still_needs_the_owner_list(self):
        with self.assertRaises(Denied):
            self.gw.call("t1", "net.fetch", {"url": "https://news.example/"}, self.allowed)

    def test_browse_is_audited_by_host_only(self):
        self.gw.call("t1", "web.browse", {"url": "https://news.example/private/path?q=1"}, self.allowed)
        lines = [json.loads(x) for x in (Path(self.tmp.name) / "audit.jsonl").read_text().splitlines()]
        text = json.dumps(lines)
        self.assertIn("web.browse", text)
        self.assertIn("news.example", text)
        self.assertNotIn("private/path", text)

    def test_browse_respects_a_policy_deny(self):
        from mahiki.policy import PolicyEngine, Policy
        class Deny:
            def decide(self, tool, tier, task_id=""):
                return ("deny", "policy says no") if tool == "web.browse" else ("allow", "")
        self.gw.policy = Deny()
        with self.assertRaises(Denied):
            self.gw.call("t1", "web.browse", {"url": "https://news.example/"}, self.allowed)


if __name__ == "__main__":
    unittest.main()


class BrowsePolicyTests(unittest.TestCase):
    """web.browse is covered by the owner's net.fetch deny and by tier-2 asks."""

    class Journal:
        def append(self, *a, **k):
            return {}

    def engine(self, policy_text):
        from mahiki.policy import PolicyEngine
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        Path(tmp.name, "policy.json").write_text(policy_text, encoding="utf-8")
        return PolicyEngine(tmp.name, self.Journal(), "u1")

    def test_net_fetch_deny_also_refuses_browse(self):
        eng = self.engine('{"version": 1, "deny_tools": ["net.fetch"]}')
        self.assertEqual(eng.decide("web.browse", 1)[0], "deny")

    def test_tier_two_ask_also_asks_for_browse(self):
        eng = self.engine('{"version": 1, "ask_tiers": [2]}')
        self.assertEqual(eng.decide("web.browse", 1)[0], "ask")

    def test_no_rules_means_browse_is_allowed(self):
        eng = self.engine('{"version": 1}')
        self.assertEqual(eng.decide("web.browse", 1)[0], "allow")

    def test_browse_text_loses_bidi_and_zero_width_characters(self):
        from mahiki.egress import clean_text
        self.assertEqual(clean_text("pay\u202e\u200b now\x1b[31m"), "pay now[31m")
        self.assertEqual(clean_text("line\none\ttwo"), "line\none\ttwo")
