"""A. SSRF and allow-list bypass (attacks 1-4)."""
from mahiki.egress import EgressDenied

from .common import EgressCase, PUBLIC


class A01UrlVariants(EgressCase):
    def test_a01_listed_host_spellings_never_reach_another_host(self):
        self.net.plan["evil"] = [PUBLIC]
        self.net.plan["evil.example"] = [PUBLIC]
        ok, refused = [], []
        for url in ("https://A.EXAMPLE./", "https://a.example../", "https://a.example:0443/",
                    "https://a.example\\@evil/", "https://a.example#@evil", "https://a.example%2e/",
                    "https://a.example%00.evil.example/", "https://evil.example?.a.example",
                    "https://a.example;@evil.example/", "HTTPS://a.example/"):
            try:
                self.fetch(url=url)
                ok.append(url)
            except EgressDenied:
                refused.append(url)
        self.assertTrue(set(self.dialled_hosts()) <= {"a.example"}, self.dialled_hosts())
        self.assertNotIn("evil", self.net.lookups)
        self.assertNotIn("evil.example", self.net.lookups)


class A02NumericHosts(EgressCase):
    def test_a02_numeric_hosts_refused_before_dns(self):
        for host in ("0x7f000001", "2130706433", "127.1", "[::1]", "017700000001", "127.0.0.1",
                     "0177.0.0.1", "[::ffff:7f00:1]", "1.1.1.1.", "0", "[64:ff9b::7f00:1]"):
            with self.subTest(host=host):
                with self.assertRaises(EgressDenied):
                    self.fetch(url=f"https://{host}/")
        self.assertEqual(self.net.lookups, [])
        self.assertEqual(self.net.sent, [])


class A03MixedAnswers(EgressCase):
    def test_a03_any_private_answer_refuses(self):
        self.net.plan["a.example"] = [PUBLIC, "10.0.0.5"]
        with self.assertRaises(EgressDenied):
            self.fetch(url="https://a.example/")
        self.net.plan["a.example"] = ["10.0.0.5", PUBLIC]
        with self.assertRaises(EgressDenied):
            self.fetch(url="https://a.example/")
        self.assertEqual(self.net.sent, [])


class A04Smuggling(EgressCase):
    def test_a04_crlf_tab_long_and_punycode(self):
        bad = ["https://a.example/%0d%0aX-Injected:%201", "https://a.example/\r\nX: 1", "https://a\t.example/",
               "https://xn--80ak6aa92e.example/", "https://a.example/" + "x" * 2001]
        for url in bad[1:]:
            with self.subTest(url=url[:40]):
                with self.assertRaises(EgressDenied):
                    self.fetch(url=url)
        # percent-encoded CRLF stays encoded: it may be sent, but never decoded into a header line
        try:
            self.fetch(url=bad[0])
        except EgressDenied:
            pass
        for s in self.net.sent:
            self.assertNotIn("\r", s["url"])
            self.assertNotIn("\n", s["url"])
        self.assertTrue(set(self.dialled_hosts()) <= {"a.example"})
