"""Device slots survive a restart; wrong approval keys lock approvals only, and the owner is alerted;
the policy command line checks and explains a user's policy.json.
"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.__main__ import main
from mahiki.adapters import ScriptedModel
from mahiki.doctor import run_checks
from mahiki.backup import load_key
from mahiki.service import ApiError, Service
from mahiki.users import LockedOut
from tests.support import good_responder


def _svc(root):
    # Signed journals, as the command line opens them, because some tests go on to use it on this folder.
    return Service(root, ScriptedModel(good_responder), journal_key=load_key(None, create=True))


class DeviceSlotsSurviveRestart(unittest.TestCase):
    def test_an_active_device_is_still_counted_after_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(d)
            svc.create_user("Ann")
            added = svc.add_device("Ann", "Ann's phone")
            svc.admit_device(svc.device_for_key(added["key"]))
            svc.release_device(added["device"]["id"])
            svc.close()
            svc = _svc(d)
            try:
                names = [s["name"] for s in svc.active_devices()]
                self.assertEqual(names, ["Ann's phone"])
            finally:
                svc.close()

    def test_a_revoked_device_is_not_restored(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(d)
            svc.create_user("Ann")
            added = svc.add_device("Ann", "Ann's phone")
            svc.admit_device(svc.device_for_key(added["key"]))
            svc.release_device(added["device"]["id"])
            svc.revoke_device(added["device"]["id"])
            svc.close()
            svc = _svc(d)
            try:
                self.assertEqual(svc.active_devices(), [])
            finally:
                svc.close()


class ApprovalLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = _svc(self.tmp.name)
        made = self.svc.create_user("Ann")
        self.key = made["key"]
        from mahiki.users import User
        self.ann = User(made["user"]["id"], "Ann")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def test_five_wrong_approval_keys_lock_approvals_not_login(self):
        for _ in range(5):
            with self.assertRaises(ApiError) as ctx:
                self.svc.step_up(self.ann, "wrong-key")
            self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(ApiError) as ctx:
            self.svc.step_up(self.ann, self.key)  # even the right key is refused while locked
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("logins still work", ctx.exception.message)
        self.assertTrue(self.svc.login("Ann", self.key)["token"])  # logins are not locked

    def test_the_lock_is_journaled_once_as_an_alert(self):
        for _ in range(7):
            with self.assertRaises(ApiError):
                self.svc.step_up(self.ann, "wrong-key")
        lines = [json.loads(x) for x in (Path(self.tmp.name) / "auth.jsonl").read_text().splitlines()]
        alerts = [x for x in lines if x.get("event") == "approval_locked"]
        self.assertEqual(len(alerts), 1)

    def test_the_alert_hook_is_off_by_default(self):
        self.assertIsNone(self.svc.on_urgent)
        for _ in range(5):
            with self.assertRaises(ApiError):
                self.svc.step_up(self.ann, "wrong-key")  # no hook set: nothing to call, no error

    def test_a_wired_hook_gets_one_urgent_approval_locked_event_per_lock(self):
        calls = []
        self.svc.on_urgent = lambda owner, kind, key: calls.append((owner, kind, key))
        for _ in range(9):
            with self.assertRaises(ApiError):
                self.svc.step_up(self.ann, "wrong-key")
        self.assertEqual(len(calls), 1)
        owner, kind, key = calls[0]
        self.assertEqual((owner, kind), (self.ann.id, "approval_locked"))
        self.assertTrue(key.isdigit())  # the key is the lock's end time, so one lock = one alert

    def test_a_failing_hook_never_breaks_the_request(self):
        def boom(owner, kind, key):
            raise RuntimeError("notifier down")
        self.svc.on_urgent = boom
        for _ in range(5):
            with self.assertRaises(ApiError) as ctx:
                self.svc.step_up(self.ann, "wrong-key")
            self.assertEqual(ctx.exception.status, 403)

    def test_doctor_shows_the_alert(self):
        for _ in range(5):
            with self.assertRaises(ApiError):
                self.svc.step_up(self.ann, "wrong-key")
        self.svc.close()
        checks = run_checks(Path(self.tmp.name), {})
        alert = [c for c in checks if c.name == "alert: approvals locked"]
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert[0].status, "WARN")
        self.assertIn("Ann", alert[0].detail)
        self.svc = _svc(self.tmp.name)  # so tearDown can close it


class PolicyCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        svc = _svc(self.tmp.name)
        self.user = svc.create_user("Ann")["user"]
        svc.close()
        self.folder = Path(self.tmp.name) / "users" / self.user["id"]
        self.folder.mkdir(parents=True, exist_ok=True)
        self.env = mock.patch.dict("os.environ", {"MAHIKI_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_check_says_valid_for_a_good_file(self):
        (self.folder / "policy.json").write_text(json.dumps({"version": 1, "deny_tools": ["fs.write"]}))
        code, text = self.run_cli("policy", "check", "--user", "Ann")
        self.assertEqual(code, 0)
        self.assertIn("valid", text)

    def test_check_names_the_problem_for_a_bad_file(self):
        (self.folder / "policy.json").write_text("{ bad")
        code, text = self.run_cli("policy", "check", "--user", "Ann")
        self.assertEqual(code, 2)
        self.assertIn("INVALID", text)

    def test_explain_prints_the_rules(self):
        (self.folder / "policy.json").write_text(json.dumps({"version": 1, "deny_tools": ["fs.write"]}))
        code, text = self.run_cli("policy", "explain", "--user", "Ann")
        self.assertEqual(code, 0)
        self.assertIn("fs.write", text)

    def test_an_unknown_user_is_reported(self):
        code, text = self.run_cli("policy", "check", "--user", "Nobody")
        self.assertEqual(code, 1)
        self.assertIn("No such user", text)


if __name__ == "__main__":
    unittest.main()
