"""The server's optional entry passphrase: sent on every request, kept per server, never shown."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from mahiki_desktop.api import ENTRY_REFUSED, ApiError, HttpApi  # noqa: E402
from mahiki_desktop.keystore import DeviceKeyStore  # noqa: E402
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402

app = QApplication.instance() or QApplication([])
PHRASE = "Tr4il-Mix!Orbit-92xq"


def no_keyring(_name):
    raise ImportError


class Gate(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        given = self.headers.get("X-Entry-Passphrase")
        Gate.seen.append(given)
        ok = given == PHRASE
        body = json.dumps({"token": "t"} if ok else {"error": "entry passphrase needed"}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):
        pass


class EntryPassphraseTest(unittest.TestCase):
    def setUp(self):
        Gate.seen = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), Gate)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def api(self):
        api = HttpApi(self.base)
        api.set_device_key("dk_test")
        return api

    def test_missing_passphrase_is_named_not_reported_as_a_wrong_key(self):
        with self.assertRaises(ApiError) as caught:
            self.api().login("Asha", "k")
        self.assertEqual(str(caught.exception), ENTRY_REFUSED)
        self.assertEqual(Gate.seen, [None])

    def test_passphrase_is_sent(self):
        api = self.api()
        api.set_entry_passphrase(PHRASE)
        self.assertTrue(api.login("Asha", "k"))
        self.assertEqual(Gate.seen, [PHRASE])

    def test_window_keeps_it_per_server_after_a_good_sign_in(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        win = MainWindow(make_qsettings(os.path.join(tmp.name, "s.ini")), runner=SyncRunner(), mock=True)
        self.assertEqual(win.sign_in.passphrase.echoMode(), QLineEdit.EchoMode.Password)
        win.mock = False  # real keeping rules, with a stand-in server and no OS keyring
        win.api = self.api()
        win.settings.server_url = self.base
        win.device_keys = DeviceKeyStore(no_keyring)
        win.device_keys.save("dk_test")
        win._entry_stores[self.base] = DeviceKeyStore(no_keyring)
        win._enter_app = lambda: None
        win.sign_in.passphrase.setText(PHRASE)
        win._signed_in("Asha", "k")
        self.assertEqual(win._entry_stores[self.base].load(), PHRASE)
        self.assertEqual(win.sign_in.passphrase.text(), "")
        win._entry_stores["https://other.example"] = DeviceKeyStore(no_keyring)
        win.settings.server_url = "https://other.example"
        self.assertEqual(win._entry_store().load(), "")


if __name__ == "__main__":
    unittest.main()
