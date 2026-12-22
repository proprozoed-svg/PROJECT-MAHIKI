"""D. DNS rebinding against pinning (13-14), the real pinned transport over loopback TLS (15),
and a slow-drip server against the per-operation timeout (N03)."""
import socket
import ssl
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mahiki import egress
from mahiki.egress import EgressDenied, pinned_transport

from .common import EgressCase, PUBLIC
from .tlsfake import TLSServer, drip_responder, make_ca_and_cert, ok_responder


class D13Rebinding(EgressCase):
    def test_a13_one_lookup_per_hop_and_pinned_public_address_dialled(self):
        answers = iter([[PUBLIC], ["127.0.0.1"], ["127.0.0.1"]])
        self.net.plan["a.example"] = lambda host: next(answers)
        self.fetch(url="https://a.example/")
        self.assertEqual(self.net.lookups, ["a.example"])
        self.assertEqual(self.net.sent[0]["pin"], PUBLIC)

    def test_a14_redirect_to_same_host_is_resolved_again(self):
        answers = iter([[PUBLIC], ["127.0.0.1"]])
        self.net.plan["a.example"] = lambda host: next(answers)
        self.net.replies = [(302, "https://a.example/next", b""), (200, None, b"ok")]
        with self.assertRaises(EgressDenied):
            self.fetch(url="https://a.example/")
        self.assertEqual([s["pin"] for s in self.net.sent], [PUBLIC])


class _Loopback(unittest.TestCase):
    """Runs the REAL pinned_transport. The CA is trusted only inside the test, and the dial to port 443 on
    the pinned address is redirected to the loopback server's port."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        folder = Path(cls.tmp.name)
        cls.ca, cls.good_cert, cls.good_key = make_ca_and_cert(folder, "a.example")
        _, cls.other_cert, cls.other_key = make_ca_and_cert(folder, "other.example")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def patched(self, server):
        real_conn = socket.create_connection
        real_ctx = ssl.create_default_context
        ca = str(self.ca)

        def conn(addr, *a, **k):
            host, port = addr
            self.dialled.append((host, port))
            return real_conn(("127.0.0.1", server.port) if port == 443 else addr, *a, **k)

        def ctx(*a, **k):
            c = real_ctx(*a, **k)
            c.load_verify_locations(ca)
            return c
        self.dialled = []
        return mock.patch.multiple(egress.socket, create_connection=conn), mock.patch.object(egress.ssl, "create_default_context", ctx)


class D15RealTLS(_Loopback):
    def test_a15_right_cert_sni_and_host(self):
        server = TLSServer(self.good_cert, self.good_key, ok_responder)
        p1, p2 = self.patched(server)
        try:
            with p1, p2:
                status, _, body = pinned_transport("https://a.example/p?q=1", "GET", None, 1000, "127.0.0.1")
        finally:
            server.close()
        self.assertEqual((status, body), (200, b"ok"))
        self.assertEqual(self.dialled, [("127.0.0.1", 443)])
        self.assertEqual(server.sni, ["a.example"])
        self.assertIn(b"\r\nHost: a.example\r\n", server.requests[0])
        self.assertTrue(server.requests[0].startswith(b"GET /p?q=1 HTTP/1.1"))

    def test_a15_cert_for_another_name_refused(self):
        server = TLSServer(self.other_cert, self.other_key, ok_responder)
        p1, p2 = self.patched(server)
        try:
            with p1, p2, self.assertRaises(EgressDenied):
                pinned_transport("https://a.example/", "GET", None, 1000, "127.0.0.1")
        finally:
            server.close()
        self.assertEqual(server.requests, [])


class N03SlowDrip(_Loopback):
    def test_n03_whole_call_has_a_deadline(self):
        """A listed host drips one byte every 0.4 s. TIMEOUT_S is set to 1 s for the test. A whole-call deadline
        would stop it near 1 s; a per-operation timeout lets it run the full 6 s (in production: 20 s per
        byte, so a 200 KB drip holds the call, and the user's chat lock, for days)."""
        server = TLSServer(self.good_cert, self.good_key, drip_responder(6.0, 0.4))
        p1, p2 = self.patched(server)
        start = time.monotonic()
        try:
            deadline = (mock.patch.object(egress, "REQUEST_DEADLINE_S", 1.0) if hasattr(egress, "REQUEST_DEADLINE_S")
                        else mock.patch.object(egress, "TIMEOUT_S", 1.0))  # whole-call deadline, when there is one
            with p1, p2, mock.patch.object(egress, "TIMEOUT_S", 1.0), deadline:
                try:
                    pinned_transport("https://a.example/", "GET", None, 1000, "127.0.0.1")
                except EgressDenied:
                    pass
        finally:
            server.close()
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 3.0, f"call ran {elapsed:.1f}s with a 1s timeout")
