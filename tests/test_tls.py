"""Bind rules, plain-HTTP flag and warning, and a real TLS handshake with a throwaway certificate.

The certificate is made by the local openssl command in a temp folder. It is never committed.
"""
import http.client
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server, plain_http_warning
from mahiki.service import Service
from mahiki.__main__ import main
from tests.support import good_responder

HAS_OPENSSL = shutil.which("openssl") is not None


def make_cert(folder: Path):
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert),
         "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost"],
        check=True, capture_output=True,
    )
    return str(cert), str(key)


class BindRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_loopback_needs_nothing_extra(self):
        server = make_server(self.svc, "127.0.0.1", 0)
        server.server_close()

    def test_other_address_without_tls_or_flag_is_refused(self):
        with self.assertRaises(ValueError) as err:
            make_server(self.svc, "0.0.0.0", 0)
        self.assertIn("TLS", str(err.exception))

    def test_other_address_with_the_plain_http_flag_is_allowed(self):
        server = make_server(self.svc, "0.0.0.0", 0, accept_plain_http=True)
        server.server_close()

    def test_missing_tls_file_is_refused_with_a_clear_message(self):
        with self.assertRaises(ValueError) as err:
            make_server(self.svc, "127.0.0.1", 0, tls=("/no/such/cert.pem", "/no/such/key.pem"))
        self.assertIn("TLS file not found", str(err.exception))

    def test_tls_allows_another_address_without_the_flag(self):
        if not HAS_OPENSSL:
            self.skipTest("openssl not installed")
        with tempfile.TemporaryDirectory() as d:
            server = make_server(self.svc, "0.0.0.0", 0, tls=make_cert(Path(d)))
            self.assertIsInstance(server.socket, ssl.SSLSocket)
            self.assertEqual(server.socket.context.minimum_version, ssl.TLSVersion.TLSv1_2)
            server.server_close()

    def test_cli_refuses_other_address_without_tls_or_flag(self):
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.tmp.name}):
            self.assertEqual(main(["serve", "--host", "0.0.0.0", "--port", "0"]), 2)

    def test_cli_needs_both_tls_files_or_neither(self):
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.tmp.name}):
            self.assertEqual(main(["serve", "--tls-cert", "x.pem"]), 2)


class Warning(unittest.TestCase):
    def test_loud_warning_only_for_plain_http_on_another_address(self):
        self.assertIsNotNone(plain_http_warning("0.0.0.0", tls=False))
        self.assertIn("PLAIN HTTP", plain_http_warning("192.168.1.20", tls=False))
        self.assertIsNone(plain_http_warning("0.0.0.0", tls=True))
        self.assertIsNone(plain_http_warning("127.0.0.1", tls=False))
        self.assertIsNone(plain_http_warning("localhost", tls=False))


@unittest.skipUnless(HAS_OPENSSL, "openssl not installed")
class Handshake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cert, cls.key = make_cert(Path(cls.tmp.name))
        cls.svc = Service(Path(cls.tmp.name) / "home", ScriptedModel(good_responder))
        cls.server = make_server(cls.svc, "127.0.0.1", 0, tls=(cls.cert, cls.key))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.svc.close()
        cls.tmp.cleanup()

    def test_https_health_works_when_the_client_trusts_the_certificate(self):
        ctx = ssl.create_default_context(cafile=self.cert)
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        conn.request("GET", "/api/v1/health")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn(b'"ok": true', resp.read())
        conn.close()

    def test_client_that_does_not_trust_the_certificate_is_refused(self):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=ssl.create_default_context(), timeout=10)
        with self.assertRaises(ssl.SSLError):
            conn.request("GET", "/api/v1/health")
        conn.close()

    def test_plain_http_to_the_tls_port_gets_no_answer(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        with self.assertRaises((http.client.HTTPException, OSError)):
            conn.request("GET", "/api/v1/health")
            conn.getresponse()
        conn.close()


if __name__ == "__main__":
    unittest.main()
