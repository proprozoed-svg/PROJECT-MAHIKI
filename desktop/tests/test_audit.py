"""Audit screen: the server's audit summary, in plain words. Fake server and mock only."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.api import SERVER_TOO_OLD, ApiError, AuditSummary, HttpApi, audit_from_json  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.audit_view import audit_sentences  # noqa: E402

APP = QApplication.instance() or QApplication([])
theme.apply(APP)

FULL = {"tools": [{"name": "fs.read", "count": 3}, {"name": "fs.write", "count": 1}],
        "approvals": {"asked": 2, "approved": 1, "denied": 0}, "denials": 1,
        "egress_hosts": ["api.example.com", "evil.example.net"], "limit_refusals": 0, "chain_ok": True}


TEST_KEY_PROMPT = lambda: "k_test_user_key"  # stands in for the approval key dialog

class ParseTests(unittest.TestCase):
    def test_a_full_summary_parses(self):
        s = audit_from_json(FULL)
        self.assertEqual(s.tools, (("fs.read", 3), ("fs.write", 1)))
        self.assertEqual(s.approvals, {"asked": 2, "approved": 1, "denied": 0})
        self.assertEqual(s.egress_hosts, ("api.example.com", "evil.example.net"))
        self.assertIs(s.chain_ok, True)

    def test_missing_or_odd_fields_are_left_empty_not_crashed_on(self):
        s = audit_from_json({"tools": "nope", "denials": "3", "chain_ok": "yes", "egress_hosts": [{"host": "x"}]})
        self.assertEqual(s, AuditSummary())


class SentenceTests(unittest.TestCase):
    def test_the_sentences_say_what_happened(self):
        lines = audit_sentences(audit_from_json(FULL))
        self.assertIn("Tools used: fs.read (3 times), fs.write (1 time).", lines)
        self.assertIn("Approvals: 2 asked, 1 approved, 0 denied.", lines)
        self.assertIn("Outside hosts contacted: api.example.com, evil.example.net.", lines)
        self.assertIn("Audit log check: intact. No line has been changed, reordered or removed.", lines)

    def test_a_failed_chain_is_said_plainly_and_missing_parts_say_not_reported(self):
        lines = audit_sentences(AuditSummary(chain_ok=False))
        self.assertTrue(any("FAILED" in t for t in lines))
        self.assertIn("Denials: not reported by the server.", lines)


class FakeServer:
    """Speaks GET /api/v1/audit/summary for one signed-in token. Set `has_route` to False for an old server."""
    has_route = True

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):
                if self.path == "/api/v1/audit/summary" and outer.has_route \
                        and self.headers.get("Authorization") == "Bearer t_ok":
                    body = json.dumps(FULL).encode()
                    self.send_response(200)
                else:
                    body = b'{"error":"not found"}'
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class HttpAuditTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeServer()

    def tearDown(self):
        self.fake.close()

    def _api(self):
        api = HttpApi(self.fake.url, device_key="dk_test_device_1")
        api._token = "t_ok"
        return api

    def test_the_summary_comes_back_parsed(self):
        s = self._api().audit_summary()
        self.assertEqual(s.denials, 1)
        self.assertIs(s.chain_ok, True)

    def test_a_server_without_the_route_gets_the_too_old_message(self):
        self.fake.has_route = False
        with self.assertRaises(ApiError) as caught:
            self._api().audit_summary()
        self.assertEqual(str(caught.exception), SERVER_TOO_OLD)
        self.assertEqual(caught.exception.status, 404)


class AuditWindowTests(unittest.TestCase):
    def test_opening_the_audit_screen_shows_the_summary_from_the_mock(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        self.assertEqual(NAV[NAV.index("Audit")], "Audit")
        win.nav.setCurrentRow(NAV.index("Audit"))
        texts = [win.audit_view.lines.item(i).text() for i in range(win.audit_view.lines.count())]
        self.assertIn("Tools used: fs.read (3 times), fs.write (1 time).", texts)

    def test_a_failed_read_shows_the_error_plainly(self):
        tmp = tempfile.mkdtemp()
        win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
        win.key_prompt = TEST_KEY_PROMPT
        win.audit_view.show_error("the server is down")
        self.assertEqual(win.audit_view.status.text(), "the server is down")
        self.assertEqual(win.audit_view.lines.count(), 0)


if __name__ == "__main__":
    unittest.main()
