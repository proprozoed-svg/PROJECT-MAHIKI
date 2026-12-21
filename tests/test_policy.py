"""Owner policy: strict parsing, quiet hours across midnight and time zones, deny and ask rules in the
gateway, fail-closed behaviour, journal entries, per-user isolation, and background pauses."""
import calendar
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from mahiki.adapters import ScriptedModel
from mahiki.egress import EgressPolicy, edit_hosts
from mahiki.gateway import Denied, NeedsApproval, ToolGateway
from mahiki.journal import Journal, verify
from mahiki.policy import POLICY_FILE, PolicyEngine, PolicyError, load, parse
from mahiki.service import Service
from tests.support import good_responder

PUB = "93.184.216.34"


def utc(y, mo, d, h, mi) -> float:
    return calendar.timegm((y, mo, d, h, mi, 0))


def write_policy(folder: Path, obj) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / POLICY_FILE).write_text(obj if isinstance(obj, str) else json.dumps(obj))


def quiet(start, end, zone):
    return {"version": 1, "quiet_hours": {"start": start, "end": end, "timezone": zone}}


class ParserTests(unittest.TestCase):
    def test_full_valid_policy(self):
        p = parse(json.dumps({"version": 1, "deny_tools": ["net.fetch"], "ask_tools": ["fs.write"],
                              "ask_tiers": [2], "quiet_hours": {"start": "22:00", "end": "07:00",
                                                                "timezone": "Europe/London"}}))
        self.assertEqual(p.deny_tools, {"net.fetch"})
        self.assertEqual(p.ask_tiers, {2})
        self.assertEqual(p.quiet.start, 22 * 60)
        self.assertEqual(p.quiet.end, 7 * 60)

    def test_empty_object_with_version_is_valid_and_has_no_rules(self):
        p = parse('{"version": 1}')
        self.assertEqual((p.deny_tools, p.ask_tools, p.ask_tiers, p.quiet), (frozenset(),) * 3 + (None,))

    def test_every_bad_file_is_refused(self):
        bad = [
            "not json", "[]", '{"deny_tools": []}', '{"version": "1"}', '{"version": true}', '{"version": 2}',
            '{"version": 1, "allow_everything": true}',                          # unknown rule
            '{"version": 1, "deny_tools": "net.fetch"}',                        # not a list
            '{"version": 1, "deny_tools": ["root.shell"]}',                     # unknown tool
            '{"version": 1, "ask_tiers": [4]}', '{"version": 1, "ask_tiers": [true]}',
            '{"version": 1, "ask_tiers": ["2"]}',
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00"}}',            # no zone
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "UTC", "x": 1}}',
            '{"version": 1, "quiet_hours": {"start": "7:00", "end": "22:00", "timezone": "UTC"}}',
            '{"version": 1, "quiet_hours": {"start": "24:00", "end": "07:00", "timezone": "UTC"}}',
            '{"version": 1, "quiet_hours": {"start": "22:60", "end": "07:00", "timezone": "UTC"}}',
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "22:00", "timezone": "UTC"}}',
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "Mars/Base"}}',
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "../etc"}}',
            '{"version": 1, "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "/etc/localtime"}}',
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(PolicyError):
                    parse(text)

    def test_load_missing_is_no_rules_and_invalid_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load(tmp), (load(tmp)[0], None))
            write_policy(Path(tmp), '{"version": 1, "deny_tools": ["nope"]}')
            policy, error = load(tmp)
            self.assertIsNone(policy)
            self.assertIn("unknown tool", error)


class QuietHoursTests(unittest.TestCase):
    def test_london_winter_window_crosses_midnight(self):
        p = parse(json.dumps(quiet("22:00", "07:00", "Europe/London")))
        q = p.quiet  # December: London is on GMT, the same as UTC
        for when, expected in [((2026, 12, 21, 21, 59), False), ((2026, 12, 21, 22, 0), True),
                               ((2026, 12, 21, 23, 59), True), ((2026, 12, 22, 0, 0), True),
                               ((2026, 12, 22, 6, 59), True), ((2026, 12, 22, 7, 0), False)]:
            with self.subTest(when=when):
                self.assertIs(q.active(utc(*when)), expected)

    def test_london_summer_follows_daylight_saving(self):
        q = parse(json.dumps(quiet("22:00", "07:00", "Europe/London"))).quiet  # July: BST is UTC+1
        self.assertFalse(q.active(utc(2026, 7, 1, 20, 59)))  # 21:59 BST
        self.assertTrue(q.active(utc(2026, 7, 1, 21, 0)))    # 22:00 BST
        self.assertTrue(q.active(utc(2026, 7, 1, 5, 59)))    # 06:59 BST
        self.assertFalse(q.active(utc(2026, 7, 1, 6, 0)))    # 07:00 BST

    def test_new_york_window_is_local_not_utc(self):
        q = parse(json.dumps(quiet("22:00", "07:00", "America/New_York"))).quiet  # December: UTC-5
        self.assertTrue(q.active(utc(2026, 12, 22, 3, 0)))   # 22:00 in New York
        self.assertFalse(q.active(utc(2026, 12, 22, 2, 59)))  # 21:59 in New York

    def test_half_hour_zone_with_a_window_across_midnight(self):
        q = parse(json.dumps(quiet("23:30", "00:30", "Asia/Kolkata"))).quiet  # UTC+5:30
        self.assertTrue(q.active(utc(2026, 12, 21, 18, 30)))   # 00:00 in Kolkata
        self.assertFalse(q.active(utc(2026, 12, 21, 17, 59)))  # 23:29 in Kolkata: not yet
        self.assertTrue(q.active(utc(2026, 12, 21, 18, 0)))    # 23:30 in Kolkata: the first quiet minute
        self.assertFalse(q.active(utc(2026, 12, 21, 19, 0)))   # 00:30 in Kolkata: the window has ended

    def test_daytime_window_that_does_not_cross_midnight(self):
        q = parse(json.dumps(quiet("09:00", "17:00", "UTC"))).quiet
        self.assertFalse(q.active(utc(2026, 12, 21, 8, 59)))
        self.assertTrue(q.active(utc(2026, 12, 21, 9, 0)))
        self.assertTrue(q.active(utc(2026, 12, 21, 16, 59)))
        self.assertFalse(q.active(utc(2026, 12, 21, 17, 0)))

    def test_engine_journals_only_the_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_policy(folder, quiet("22:00", "07:00", "UTC"))
            journal = Journal(folder / "journal.jsonl")
            clock = {"t": utc(2026, 12, 21, 21, 0)}
            engine = PolicyEngine(folder, journal, "u", clock=lambda: clock["t"])
            self.assertFalse(engine.quiet_now())
            self.assertFalse(engine.quiet_now())
            clock["t"] = utc(2026, 12, 21, 22, 0)
            self.assertTrue(engine.quiet_now())
            self.assertTrue(engine.quiet_now())
            clock["t"] = utc(2026, 12, 22, 7, 0)
            self.assertFalse(engine.quiet_now())
            events = [json.loads(line)["event"] for line in (folder / "journal.jsonl").read_text().splitlines()]
            self.assertEqual(events, ["policy_quiet", "policy_quiet"])  # paused, then resumed
            self.assertTrue(verify(folder / "journal.jsonl")[0])


class GatewayRuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        edit_hosts(self.folder, add="api.example.com")
        self.sent = []
        self.journal = Journal(self.folder / "journal.jsonl")
        self.engine = PolicyEngine(self.folder, self.journal, "ana")
        egress = EgressPolicy(self.folder, resolver=lambda h: [PUB],
                              transport=lambda u, m, b, l, pin=None, headers=None: (self.sent.append(u), 200, None, b"ok")[1:])
        self.egress = egress

    def tearDown(self):
        self.tmp.cleanup()

    def gateway(self, approver=None):
        return ToolGateway(self.folder / "sb", approver=approver, egress=self.egress, policy=self.engine)

    def events(self):
        path = self.folder / "journal.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)["event"] for line in path.read_text().splitlines()]

    def test_no_policy_file_changes_nothing(self):
        self.gateway().call("t", "net.fetch", {"url": "https://api.example.com/x"}, {"net.fetch"})
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.events(), [])

    def test_deny_tools_refuses_before_anything_runs_and_journals_it(self):
        write_policy(self.folder, {"version": 1, "deny_tools": ["net.fetch"]})
        with self.assertRaisesRegex(Denied, "net.fetch is not allowed for this user"):
            self.gateway().call("t", "net.fetch", {"url": "https://api.example.com/x"}, {"net.fetch"})
        self.assertEqual(self.sent, [])
        self.assertIn("policy_deny", self.events())

    def test_ask_tiers_routes_tier2_through_the_owner_approval(self):
        write_policy(self.folder, {"version": 1, "ask_tiers": [2]})
        with self.assertRaises(NeedsApproval):
            self.gateway(approver=lambda *a: False).call("t", "net.fetch",
                                                         {"url": "https://api.example.com/x"}, {"net.fetch"})
        self.assertEqual(self.sent, [])
        self.gateway(approver=lambda *a: True).call("t", "net.fetch",
                                                    {"url": "https://api.example.com/x"}, {"net.fetch"})
        self.assertEqual(len(self.sent), 1)
        # the denied call decides once; the approved call decides, and decides again after the approval (re-check)
        self.assertEqual(self.events().count("policy_ask"), 3)

    def test_ask_tools_needs_approval_without_an_approver(self):
        write_policy(self.folder, {"version": 1, "ask_tools": ["fs.write"]})
        with self.assertRaises(NeedsApproval):
            self.gateway().call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})

    def test_invalid_file_refuses_above_read_and_journals_once(self):
        write_policy(self.folder, '{"version": 1, "deny_tools": ["bogus"]}')
        gw = self.gateway()
        (self.folder / "sb").mkdir(exist_ok=True)
        (self.folder / "sb" / "r.txt").write_text("hello")
        for _ in range(3):
            with self.assertRaisesRegex(Denied, "policy.json is invalid"):
                gw.call("t", "fs.write", {"path": "a.txt", "content": "x"}, {"fs.write"})
        self.assertEqual(gw.call("t", "fs.read", {"path": "r.txt"}, {"fs.read"}), "hello")
        self.assertEqual(self.events().count("policy_invalid"), 1)
        self.assertTrue(verify(self.folder / "journal.jsonl")[0])

    def test_invalid_file_pauses_background_for_the_owner(self):
        write_policy(self.folder, "{broken")
        self.assertTrue(self.engine.quiet_now())

    def test_rules_are_per_user_folder(self):
        other = Path(tempfile.mkdtemp())
        write_policy(self.folder, {"version": 1, "deny_tools": ["net.fetch"]})
        edit_hosts(other, add="api.example.com")
        other_engine = PolicyEngine(other, Journal(other / "journal.jsonl"), "ben")
        self.assertEqual(other_engine.decide("net.fetch", 2), ("allow", ""))
        self.assertEqual(self.engine.decide("net.fetch", 2)[0], "deny")


class BackgroundPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = Service(self.tmp.name, ScriptedModel(good_responder))
        self.ana, _ = self.svc.users.create("Ana")
        self.ben, _ = self.svc.users.create("Ben")
        self.cy, _ = self.svc.users.create("Cy")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def task(self, user):
        body = {"goal": "write", "steps": [{"tool": "fs.write", "args": {"path": "p.txt", "content": "x"}}],
                "grants": ["fs.write"]}
        return self.svc.create_task(user, body)["id"]

    def state(self, user, task_id):
        return self.svc.background.get(user.id, task_id)["state"]

    def window_around_now(self):
        now = dt.datetime.now(dt.timezone.utc)
        minute = now.hour * 60 + now.minute
        fmt = lambda m: f"{(m // 60) % 24:02d}:{m % 60:02d}"
        return fmt((minute - 2) % 1440), fmt((minute + 60) % 1440)

    def test_quiet_hours_pause_only_that_owners_steps(self):
        start, end = self.window_around_now()
        write_policy(self.svc.workspaces.root / self.ana.id, quiet(start, end, "UTC"))
        ana_task = self.task(self.ana)
        ben_task = self.task(self.ben)
        self.svc.worker.run_once()  # picks the oldest task whose owner is not paused: Ben's
        self.assertEqual(self.state(self.ana, ana_task), "queued")
        self.assertNotEqual(self.state(self.ben, ben_task), "queued")

    def test_outside_the_window_the_owner_runs_normally(self):
        start, end = self.window_around_now()
        far_start = f"{(int(start[:2]) + 6) % 24:02d}:{start[3:]}"
        far_end = f"{(int(end[:2]) + 6) % 24:02d}:{end[3:]}"
        write_policy(self.svc.workspaces.root / self.cy.id, quiet(far_start, far_end, "UTC"))
        cy_task = self.task(self.cy)
        self.assertTrue(self.svc.worker.run_once())
        self.assertNotEqual(self.state(self.cy, cy_task), "queued")

    def test_invalid_policy_keeps_the_owners_tasks_queued(self):
        write_policy(self.svc.workspaces.root / self.cy.id, '{"version": 1, "unknown": 1}')
        cy_task = self.task(self.cy)
        self.assertFalse(self.svc.worker.run_once())
        self.assertEqual(self.state(self.cy, cy_task), "queued")


if __name__ == "__main__":
    unittest.main()
