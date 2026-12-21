"""Tests for the trusted proxy setting: X-Forwarded-For is read only from listed proxies."""
import http.client
import json
import tempfile
import threading
import unittest

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server, parse_trusted_proxies, source_address
from mahiki.service import Service
from tests.support import good_responder
from tests.support import device_headers

ENV_KEY = "adm_proxy_test_key_1234567890"
WRONG = "adm_wrong_key_xxxxxxxxxxx"


class SourceAddress(unittest.TestCase):
    def test_no_header_uses_the_connection_address(self):
        self.assertEqual(source_address("10.0.0.5", None, frozenset()), "10.0.0.5")

    def test_a_spoofed_header_from_an_untrusted_address_is_ignored(self):
        self.assertEqual(source_address("10.0.0.5", "1.2.3.4", frozenset()), "10.0.0.5")
        self.assertEqual(source_address("10.0.0.5", "1.2.3.4", frozenset({"192.168.1.1"})), "10.0.0.5")

    def test_a_header_from_a_trusted_proxy_is_read(self):
        self.assertEqual(source_address("127.0.0.1", "10.0.0.9", frozenset({"127.0.0.1"})), "10.0.0.9")

    def test_the_rightmost_untrusted_address_is_the_client(self):
        # The client sent "1.1.1.1" itself, but the trusted proxy appended the address it saw.
        trusted = frozenset({"127.0.0.1", "192.168.1.5"})
        self.assertEqual(source_address("127.0.0.1", "1.1.1.1, 10.0.0.9, 192.168.1.5", trusted), "10.0.0.9")

    def test_an_unreadable_header_falls_back_to_the_connection(self):
        self.assertEqual(source_address("127.0.0.1", "not-an-ip", frozenset({"127.0.0.1"})), "127.0.0.1")

    def test_when_every_hop_is_trusted_the_connection_is_used(self):
        trusted = frozenset({"127.0.0.1", "192.168.1.5"})
        self.assertEqual(source_address("127.0.0.1", "192.168.1.5", trusted), "127.0.0.1")

    def test_an_invalid_trusted_proxy_is_refused(self):
        with self.assertRaises(ValueError):
            parse_trusted_proxies(["not-an-ip"])

    def test_a_proxy_address_is_normalised(self):
        self.assertEqual(parse_trusted_proxies([" 127.0.0.1 "]), frozenset({"127.0.0.1"}))


class OverHttp(unittest.TestCase):
    def start(self, trusted):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.server = make_server(self.svc, port=0, admin_key=ENV_KEY, trusted_proxies=trusted)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        if hasattr(self, "server"):
            self.server.shutdown()
            self.server.server_close()
            self.svc.close()
            self.tmp.cleanup()

    def post(self, key, forwarded=None):
        headers = {"X-Requested-With": "mahiki", "X-Admin-Key": key, "Content-Type": "application/json",
                   **device_headers(self.svc)}
        if forwarded is not None:
            headers["X-Forwarded-For"] = forwarded
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/v1/users", body=json.dumps({"name": "Probe"}).encode(), headers=headers)
        resp = conn.getresponse()
        status = resp.status
        resp.read()
        conn.close()
        return status

    def test_spoofed_headers_do_not_escape_the_lock_without_a_trusted_proxy(self):
        self.start(trusted=())
        for i in range(5):
            self.assertEqual(self.post(WRONG, forwarded=f"10.9.9.{i}"), 403)
        # Each attempt claimed a new address, but the connection is the same one, so it stays locked.
        self.assertEqual(self.post(WRONG, forwarded="10.9.9.200"), 429)

    def test_forwarded_addresses_do_not_give_admin_key_guesses_a_new_budget(self):
        # The admin-key limit keys on the socket peer, never X-Forwarded-For, even behind a trusted proxy.
        self.start(trusted=("127.0.0.1",))
        for _ in range(5):
            self.assertEqual(self.post(WRONG, forwarded="10.0.0.9"), 403)
        self.assertEqual(self.post(WRONG, forwarded="10.0.0.9"), 429)
        self.assertEqual(self.post(WRONG, forwarded="10.0.0.10"), 429)  # a new forwarded address gets no new budget

    def test_a_spoofed_header_from_an_untrusted_connection_is_ignored_with_a_proxy_set(self):
        # The proxy is 192.168.1.1; this test connects from 127.0.0.1, which is not trusted.
        self.start(trusted=("192.168.1.1",))
        for i in range(5):
            self.assertEqual(self.post(WRONG, forwarded=f"10.7.7.{i}"), 403)
        self.assertEqual(self.post(WRONG, forwarded="10.7.7.99"), 429)

    def test_the_right_key_still_works_behind_a_trusted_proxy(self):
        self.start(trusted=("127.0.0.1",))
        for _ in range(5):
            self.post(WRONG, forwarded="10.0.0.9")
        self.assertEqual(self.post(ENV_KEY, forwarded="10.0.0.9"), 201)

    def test_make_server_refuses_an_invalid_proxy(self):
        with tempfile.TemporaryDirectory() as root:
            svc = Service(root, ScriptedModel(good_responder))
            try:
                with self.assertRaises(ValueError):
                    make_server(svc, port=0, admin_key=ENV_KEY, trusted_proxies=["nope"])
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
