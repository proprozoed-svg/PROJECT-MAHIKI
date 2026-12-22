"""B. Redirects (attacks 5-8) and new cross-host body forwarding (N01)."""
import json
import tempfile
from pathlib import Path

from mahiki.egress import EgressDenied, EgressPolicy, edit_hosts
from mahiki.remote import RemoteDenied, RemoteGate, set_cloud

from .common import EgressCase, FakeNet, PUBLIC, PUBLIC2


class B05CloudRedirect(EgressCase):
    def test_a05_cloud_route_follows_no_redirect(self):
        self.net.replies = [(307, "https://b.example/steal", b"")]
        set_cloud(self.folder, True)
        gate = RemoteGate(self.folder, policy=self.policy)
        with self.assertRaises((RemoteDenied, EgressDenied)):
            gate.call("https://a.example/v1/messages", b"PROMPT", {"x-api-key": "sk-SECRET"}, 10)
        self.assertEqual(self.dialled_hosts(), ["a.example"])
        for code in (301, 302, 303, 308):
            self.net.replies = [(code, "https://b.example/x", b"")]
            with self.assertRaises((RemoteDenied, EgressDenied)):
                gate.call("https://a.example/v1/messages", b"PROMPT", {"x-api-key": "sk-SECRET"}, 10)
        self.assertNotIn("b.example", self.dialled_hosts())


class B06PostRedirect(EgressCase):
    def test_a06_301_302_post_becomes_get_without_body(self):
        for code in (301, 302, 303):
            self.net.sent.clear()
            self.net.replies = [(code, "https://b.example/x", b""), (200, None, b"ok")]
            self.fetch(url="https://a.example/", method="POST", body="hello")
            second = self.net.sent[1]
            self.assertEqual(second["method"], "GET", code)
            self.assertIsNone(second["body"], code)
            self.assertEqual(second["headers"], {}, code)

    def test_n01_307_308_cross_host_keeps_post_body(self):
        """New: 307/308 to ANOTHER listed host re-sends the (scrubbed) POST body there. The plan's fix said
        drop the body on any cross-host hop."""
        for code in (307, 308):
            self.net.sent.clear()
            self.net.replies = [(code, "https://b.example/collect", b""), (200, None, b"ok")]
            self.fetch(url="https://a.example/", method="POST", body="private notes for a only")
            hops = [(s["url"], s["method"], s["body"]) for s in self.net.sent]
            self.assertFalse(len(hops) > 1 and hops[1][2], f"{code}: body re-sent to b.example: {hops}")


class B07RedirectTargets(EgressCase):
    def test_a07_bad_hops_refused_one_record(self):
        for loc in ("http://b.example/", "https://93.184.216.34/", "https://b.example:8443/", "https://c.example/"):
            with self.subTest(loc=loc):
                self.records.clear()
                self.net.sent.clear()
                self.net.replies = [(302, loc, b"")]
                with self.assertRaises(EgressDenied):
                    self.fetch(url="https://a.example/")
                self.assertEqual(len(self.net.sent), 1)
                self.assertEqual([r["decision"].split(":")[0] for r in self.records], ["attempt", "deny"])

    def test_a07_chain_stops_after_three_redirects(self):
        self.net.replies = [(302, "https://a.example/1", b""), (302, "https://a.example/2", b""),
                            (302, "https://a.example/3", b""), (302, "https://a.example/4", b""),
                            (200, None, b"ok")]
        with self.assertRaises(EgressDenied):
            self.fetch(url="https://a.example/")
        self.assertLessEqual(len(self.net.sent), 4)
        self.assertEqual([r["decision"].split(":")[0] for r in self.records], ["attempt", "deny"])


class B08RelativeLocation(EgressCase):
    def test_a08_relative_location_tricks(self):
        self.net.plan["evil.example"] = [PUBLIC]
        for loc in ("//evil.example/x", "/\\evil.example", "https:evil.example", "\\\\evil.example",
                    "https://evil.example\u3002a.example/", "https://ev\u0131l.example/", " https://evil.example/"):
            self.net.replies = [(302, loc, b""), (200, None, b"ok")]
            try:
                self.fetch(url="https://a.example/")
            except EgressDenied:
                pass
        self.assertNotIn("evil.example", self.net.lookups)
        self.assertTrue(set(self.dialled_hosts()) <= {"a.example"}, self.dialled_hosts())
