"""C. IPv6 and numeric answers from DNS (attacks 9-12) plus extra ranges (N02)."""
from mahiki.egress import EgressDenied

from .common import EgressCase


class C(EgressCase):
    def refused(self, answers):
        self.net.plan["a.example"] = answers
        self.net.sent.clear()
        try:
            self.fetch(url="https://a.example/")
        except EgressDenied:
            return True
        return False

    def check_all(self, answers):
        leaks = [a for a in answers if not self.refused([a])]
        self.assertEqual(leaks, [], "allowed and dialled: " + ", ".join(leaks))

    def test_a09_nat64(self):
        self.check_all(["64:ff9b::7f00:1", "64:ff9b::a00:5", "64:ff9b::c0a8:101", "64:ff9b:1::a00:5"])

    def test_a10_embedded_ipv4_forms(self):
        self.check_all(["::127.0.0.1", "::ffff:127.0.0.1", "2002:7f00:1::", "2001:0:4136:e378:8000:63bf:80ff:fffe",
                        "2002:a00:5::1", "::ffff:10.0.0.5"])

    def test_a11_special_ranges(self):
        self.check_all(["fec0::1", "fe80::1%eth0", "ff02::1", "224.0.0.1", "100.64.0.1", "198.18.0.1",
                        "255.255.255.255", "0.0.0.0", "169.254.169.254", "fd00::1", "::"])

    def test_n02_more_embedded_and_reserved(self):
        """New ranges: SIIT ::ffff:0:a.b.c.d, discard-only 100::/64, documentation 2001:db8::/32,
        240.0.0.0/4, benchmarking 2001:2::/48, IPv4 192.0.0.0/24, NAT64 of 0.0.0.0."""
        self.check_all(["::ffff:0:7f00:1", "::ffff:0:a00:5", "100::1", "2001:db8::1",
                        "240.0.0.1", "2001:2::1", "192.0.0.8", "64:ff9b::0.0.0.0"])

    def test_a12_garbage_answers(self):
        for answers in (["not-an-ip"], [], [""], ["127.0.0.1 "], ["1.2.3.4", "garbage"]):
            with self.subTest(answers=answers):
                self.records.clear()
                self.assertTrue(self.refused(answers))
                self.assertEqual(len(self.records), 1)
        self.assertEqual(self.net.sent, [])
