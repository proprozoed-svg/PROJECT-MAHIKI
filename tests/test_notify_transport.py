"""The real POST helper against a local server: redirects and proxies must never receive the credentials."""
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from mahiki import notify


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.seen = seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path.startswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                elif self.path == "/garbage":
                    self.wfile.write(b"not http at all\r\n\r\n")
                    return
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def post(self, path):
        return notify._post(self.base + path, {"Authorization": "Basic c2VjcmV0"}, b"{}")

    def test_redirect_is_refused_and_not_followed(self):
        with self.assertRaises(notify.Permanent):
            self.post("/redirect")
        self.assertEqual(self.seen, ["/redirect"])

    def test_broken_reply_is_retried_later(self):
        with self.assertRaises(notify.Transient):
            self.post("/garbage")

    def test_plain_http_ignores_the_environment_proxy(self):
        env = {"http_proxy": "http://127.0.0.1:1", "no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.post("/ok"), {})


if __name__ == "__main__":
    unittest.main()
