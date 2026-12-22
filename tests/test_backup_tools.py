"""Restore dry run, backup verify for a folder, and the schedule helper (prints only)."""
import hashlib
import io
import os
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mahiki import __main__ as cli
from mahiki.backup import BackupError, create_backup, plan_restore, restore_backup, verify_backups
from mahiki.schedule import parse_time, render_all, render_launchd, render_schtasks
from tests.test_backup import make_home

from tests.backup_key import stop_test_key, use_test_key


def setUpModule():
    use_test_key()


def tearDownModule():
    stop_test_key()



def _snapshot_tree(root: Path) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


class RestoreCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        make_home(self.home)
        self.archive = create_backup(self.home, self.root / "bk")

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_lists_changes_and_writes_nothing(self):
        target = self.root / "target"
        target.mkdir()
        (target / "users.db").write_bytes(b"not the same")  # a changed file
        (target / "extra.txt").write_text("only here")      # a file only the target has
        before = _snapshot_tree(target)
        plan = plan_restore(self.archive, target)
        self.assertEqual(_snapshot_tree(target), before)  # nothing written, nothing moved
        self.assertIn("users.db", plan["changed"])
        self.assertIn("extra.txt", plan["only_in_home"])
        self.assertTrue(plan["home_has_data"])
        self.assertTrue(plan["new"] or plan["same"])

    def test_plan_on_an_empty_folder_says_everything_is_new(self):
        empty = self.root / "empty"
        plan = plan_restore(self.archive, empty)
        self.assertFalse(plan["home_has_data"])
        self.assertFalse(plan["changed"])
        self.assertFalse(plan["only_in_home"])
        self.assertTrue(plan["new"])
        self.assertFalse(empty.exists())  # not even the folder is created

    def test_plan_still_refuses_a_damaged_archive(self):
        bad = self.root / "bad.zip"
        bad.write_bytes(b"not a zip")
        with self.assertRaises(BackupError):
            plan_restore(bad, self.root / "x")

    def test_cli_check_exits_zero_and_leaves_home_alone(self):
        before = _snapshot_tree(self.home)
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home)}):
            self.assertEqual(cli.main(["restore", str(self.archive), "--check"]), 0)
        self.assertEqual(_snapshot_tree(self.home), before)


class VerifyFolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        make_home(self.home)
        self.dest = self.root / "bk"
        self.good = create_backup(self.home, self.dest, clock=lambda: 1_800_000_000)
        self.second = create_backup(self.home, self.dest, clock=lambda: 1_800_000_100)

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_backup_in_a_folder_is_checked(self):
        results = verify_backups(self.dest)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(ok for _, ok, _ in results))

    def test_a_tampered_backup_is_reported_and_the_folder_is_not_changed(self):
        with zipfile.ZipFile(self.second) as zf:
            members = [(i.filename, zf.read(i)) for i in zf.infolist()]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, body in members:
                if name.endswith("/memory.db"):
                    body = body[:-1] + bytes([body[-1] ^ 0xFF])
                zf.writestr(name, body)
        self.second.write_bytes(buf.getvalue())
        before = _snapshot_tree(self.dest)
        results = dict((name, (ok, msg)) for name, ok, msg in verify_backups(self.dest))
        self.assertFalse(results[self.second.name][0])
        self.assertTrue(results[self.good.name][0])
        self.assertEqual(_snapshot_tree(self.dest), before)

    def test_a_single_file_can_be_checked(self):
        results = verify_backups(self.good)
        self.assertEqual(results, [(self.good.name, True, "ok")])

    def test_an_empty_folder_is_an_error(self):
        empty = self.root / "none"
        empty.mkdir()
        with self.assertRaises(BackupError):
            verify_backups(empty)

    def test_cli_verify_exit_codes(self):
        self.assertEqual(cli.main(["backup", "verify", str(self.dest)]), 0)
        self.second.write_bytes(b"junk")
        self.assertEqual(cli.main(["backup", "verify", str(self.dest)]), 1)
        self.assertEqual(cli.main(["backup", "verify"]), 2)  # usage


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path("/srv/mahiki")

    def test_time_must_be_24_hour_hh_mm(self):
        self.assertEqual(parse_time("02:30"), (2, 30))
        for bad in ("2:30", "24:00", "12:60", "noon", ""):
            with self.assertRaises(ValueError):
                parse_time(bad)

    def test_all_three_entries_render(self):
        entries = render_all("/usr/bin/python3", self.repo, "/mnt/backups", 14, "02:30", "daily")
        self.assertEqual(len(entries), 3)
        cron = next(v for k, v in entries.items() if k.startswith("cron"))
        self.assertEqual(cron, "30 2 * * * cd /srv/mahiki && /usr/bin/python3 -m mahiki backup "
                               "--to /mnt/backups --keep 14")

    def test_weekly_uses_sunday(self):
        entries = render_all("python3", self.repo, "/b", 7, "23:05", "weekly")
        cron = next(v for k, v in entries.items() if k.startswith("cron"))
        self.assertTrue(cron.startswith("5 23 * * 0 "))
        schtasks = next(v for k, v in entries.items() if k.startswith("Windows"))
        self.assertIn("/SC WEEKLY /D SUN", schtasks)

    def test_launchd_is_valid_plist_with_the_time(self):
        text = render_launchd("/usr/bin/python3", "/srv/mahiki", "/b & c", 3, 4, 5, "daily", "/h")
        data = plistlib.loads(text.encode())
        self.assertEqual(data["Label"], "com.mahiki.backup")
        self.assertEqual(data["StartCalendarInterval"], {"Hour": 4, "Minute": 5})
        self.assertIn("/b & c", data["ProgramArguments"])  # escaped properly, read back intact
        self.assertEqual(data["EnvironmentVariables"], {"MAHIKI_HOME": "/h"})

    def test_schtasks_has_schedule_and_time(self):
        text = render_schtasks("C:\\Py\\python.exe", "C:\\mahiki", "D:\\bk", 14, 2, 30, "daily")
        self.assertIn("/SC DAILY", text)
        self.assertIn("/ST 02:30", text)
        self.assertIn("backup", text)

    def test_bad_inputs_are_refused(self):
        with self.assertRaises(ValueError):
            render_all("python3", self.repo, "/b", 0, "02:30", "daily")
        with self.assertRaises(ValueError):
            render_all("python3", self.repo, "/b", 3, "02:30", "hourly")

    def test_cli_prints_only_and_creates_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "would-be-backups"
        with mock.patch("sys.stdout") as out:
            code = cli.main(["schedule-backup", "--to", str(dest), "--time", "01:15"])
        self.assertEqual(code, 0)
        printed = "".join(c.args[0] for c in out.write.call_args_list)
        self.assertIn("15 1 * * * cd ", printed)  # the cron line for 01:15
        self.assertIn("Nothing was installed", printed)
        self.assertFalse(dest.exists())
        self.assertEqual(list(Path(tmp.name).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
