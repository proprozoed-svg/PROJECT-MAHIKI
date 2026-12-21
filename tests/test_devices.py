"""Device allow-list: every request needs a registered device key bound to the user; at most
MAX devices are active at once (a request in flight or a session used within the idle time);
revoking a device refuses its key at once and ends its sessions.
"""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.api import make_server
from mahiki.devices import DeviceLimit, DeviceSlots
from mahiki.service import ApiError, Service
from tests.support import good_responder

ADMIN = "adm_device_test_key_0123456789"


class Slots(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.slots = DeviceSlots(3, clock=lambda: self.now[0], idle_s=60)

    def test_the_fourth_device_is_refused_and_told_who_is_active(self):
        for name in ("Mom's phone", "Dad's laptop", "Kitchen tablet"):
            self.slots.admit(name.replace(" ", "-"), name)
            self.slots.release(name.replace(" ", "-"))
        with self.assertRaises(DeviceLimit) as ctx:
            self.slots.admit("d4", "Guest phone")
        self.assertEqual(sorted(ctx.exception.active), sorted(["Mom's phone", "Dad's laptop", "Kitchen tablet"]))

    def test_a_known_device_is_never_refused_by_the_limit(self):
        for d in ("a", "b", "c"):
            self.slots.admit(d, d)
        self.slots.admit("a", "a")  # already active: another request is fine
        self.slots.release("a")

    def test_an_idle_session_expires_and_frees_its_slot(self):
        for d in ("a", "b", "c"):
            self.slots.admit(d, d)
            self.slots.release(d)
        self.now[0] += 61
        self.slots.admit("d", "d")  # a, b and c have been idle for longer than the idle time
        self.assertEqual(len(self.slots.snapshot()), 1)

    def test_a_request_in_flight_keeps_its_slot_past_the_idle_time(self):
        self.slots.limit = 1
        self.slots.admit("a", "a")
        self.now[0] += 61
        with self.assertRaises(DeviceLimit):
            self.slots.admit("b", "b")
        self.slots.release("a")
        self.slots.admit("b", "b")  # now a is idle, so b gets the slot

    def test_concurrent_requests_never_admit_more_than_the_limit(self):
        slots = DeviceSlots(3)  # real clock
        barrier = threading.Barrier(10)
        admitted, refused = [], []
        guard = threading.Lock()

        def hit(i):
            barrier.wait()
            try:
                slots.admit(f"dev{i}", f"dev{i}")
            except DeviceLimit:
                with guard:
                    refused.append(i)
                return
            with guard:
                admitted.append(i)
            threading.Event().wait(0.2)  # hold the slot while the others try
            slots.release(f"dev{i}")

        threads = [threading.Thread(target=hit, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(admitted), 3)
        self.assertEqual(len(refused), 7)


class Service_(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svc = Service(self.root, ScriptedModel(good_responder))
        self.ann = self.svc.create_user("Ann")
        self.bob = self.svc.create_user("Bob")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_revoke_refuses_the_key_at_once_and_keeps_an_in_flight_request(self):
        added = self.svc.add_device("Ann", "Ann's phone")
        key = added["key"]
        device = self.svc.device_for_key(key)
        self.svc.admit_device(device)  # a request in flight
        self.svc.revoke_device(added["device"]["id"][:8])
        self.assertIsNone(self.svc.device_for_key(key))
        self.assertEqual(len(self.svc.active_devices()), 1)  # still running
        self.svc.release_device(device["id"])
        self.assertEqual(self.svc.active_devices(), [])

    def test_a_revoke_ends_the_sessions_started_from_the_device(self):
        added = self.svc.add_device("Ann", "Ann's phone")
        device = self.svc.device_for_key(added["key"])
        token = self.svc.login("Ann", self.ann["key"], "local", device)["token"]
        self.assertIsNotNone(self.svc.user_for_token(token))
        self.svc.revoke_device(added["device"]["id"])
        self.assertIsNone(self.svc.user_for_token(token))

    def test_a_device_key_cannot_log_in_another_account(self):
        added = self.svc.add_device("Ann", "Ann's phone")
        device = self.svc.device_for_key(added["key"])
        with self.assertRaises(ApiError) as ctx:
            self.svc.login("Bob", self.bob["key"], "local", device)
        # Same answer as a wrong key, so the device cannot tell a right key from a wrong one.
        self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(ApiError) as wrong:
            self.svc.login("Bob", "not-the-key-at-all-1234", "local", device)
        self.assertEqual((wrong.exception.status, wrong.exception.message), (401, ctx.exception.message))

    def test_device_events_are_journaled_without_the_key(self):
        added = self.svc.add_device("Ann", "Ann's phone")
        self.svc.revoke_device(added["device"]["id"])
        text = (self.root / "auth.jsonl").read_text()
        self.assertIn("device_added", text)
        self.assertIn("device_revoked", text)
        self.assertNotIn(added["key"], text)
        self.assertNotIn("Ann's phone", text)

    def test_a_device_name_must_be_plain_text(self):
        with self.assertRaises(ApiError):
            self.svc.add_device("Ann", "x" * 60)

    def test_the_limit_is_between_one_and_twenty(self):
        with self.assertRaises(ValueError):
            self.svc.set_device_limit(0)
        self.svc.set_device_limit(5)
        self.assertEqual(self.svc.slots.limit, 5)


class OverHttp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.server = make_server(self.svc, port=0, admin_key=ADMIN)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.keys = {}
        for name in ("Ann", "Bob", "Cy", "Dee"):
            self.keys[name] = self.svc.create_user(name)["key"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.svc.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, device=None, token=None, admin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"X-Requested-With": "mahiki", "Content-Type": "application/json", "Host": "127.0.0.1"}
        if device:
            headers["X-Device-Key"] = device
        if token:
            headers["Authorization"] = "Bearer " + token
        if admin:
            headers["X-Admin-Key"] = admin
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def test_a_request_without_a_device_key_is_refused_even_with_a_user_key(self):
        status, _ = self.call("POST", "/api/v1/login", {"name": "Ann", "key": self.keys["Ann"]})
        self.assertEqual(status, 401)

    def test_a_fourth_device_gets_429_that_names_the_active_devices(self):
        for name in ("Ann", "Bob", "Cy"):
            key = self.svc.add_device(name, f"{name}'s phone")["key"]
            status, _ = self.call("POST", "/api/v1/login", {"name": name, "key": self.keys[name]}, device=key)
            self.assertEqual(status, 200)
        key = self.svc.add_device("Dee", "Dee's phone")["key"]
        status, body = self.call("POST", "/api/v1/login", {"name": "Dee", "key": self.keys["Dee"]}, device=key)
        self.assertEqual(status, 429)
        self.assertIn("3 devices are already in use", body["error"])
        self.assertIn("Ann's phone", body["error"])

    def test_a_revoked_device_is_refused_at_once(self):
        added = self.svc.add_device("Ann", "Ann's phone")
        status, _ = self.call("POST", "/api/v1/login", {"name": "Ann", "key": self.keys["Ann"]}, device=added["key"])
        self.assertEqual(status, 200)
        self.svc.revoke_device(added["device"]["id"])
        status, _ = self.call("POST", "/api/v1/login", {"name": "Ann", "key": self.keys["Ann"]}, device=added["key"])
        self.assertEqual(status, 401)

    def test_a_device_used_with_another_accounts_token_is_refused(self):
        ann_dev = self.svc.add_device("Ann", "Ann's phone")["key"]
        bob_token = self.svc.login("Bob", self.keys["Bob"])["token"]
        status, _ = self.call("GET", "/api/v1/me", device=ann_dev, token=bob_token)
        self.assertEqual(status, 403)

    def test_status_lists_devices_only_for_the_owner(self):
        key = self.svc.add_device("Bob", "Bob's phone")["key"]
        token = self.svc.login("Bob", self.keys["Bob"])["token"]
        status, body = self.call("GET", "/api/v1/status", device=key, token=token)
        self.assertEqual(status, 200)
        self.assertNotIn("devices", body)
        status, body = self.call("GET", "/api/v1/status", device=key, token=token, admin=ADMIN)
        self.assertEqual(status, 200)
        self.assertIn("devices", body)
        self.assertEqual(body["device_limit"], 3)


class DoctorShowsDevices(unittest.TestCase):
    def test_doctor_warns_without_devices_and_lists_them_with_one(self):
        from mahiki.doctor import run_checks
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            svc = Service(home, ScriptedModel(good_responder))
            svc.create_user("Ann")
            svc.close()
            before = [c for c in run_checks(home, {}) if c.name == "devices"]
            self.assertEqual(before[0].status, "WARN")
            svc = Service(home, ScriptedModel(good_responder))
            svc.add_device("Ann", "Ann's phone")
            svc.close()
            after = [c for c in run_checks(home, {}) if c.name == "devices"]
            self.assertEqual(after[0].status, "PASS")
            self.assertIn("1 registered", after[0].detail)


if __name__ == "__main__":
    unittest.main()
