"""mahiki doctor: each check reports PASS, WARN or FAIL with a fix, reads only, and never uses the network."""
import io
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki import doctor
from mahiki.__main__ import main
from mahiki.backup import load_key
from mahiki.journal import Journal

KEY = "adm_doctor_test_key_1234567890a"
POSIX = os.name != "nt"
OPENSSL = shutil.which("openssl")


def statuses(checks):
    return {c.name: c.status for c in checks}


def find(checks, name):
    return [c for c in checks if c.name == name]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        if POSIX:
            os.chmod(self.home, 0o700)

    def tearDown(self):
        self.tmp.cleanup()

    def run_checks(self, env=None, **kw):
        return doctor.run_checks(self.home, env or {}, **kw)


class Folders(Base):
    @unittest.skipUnless(POSIX, "modes are POSIX only")
    def test_a_private_folder_passes_and_an_open_one_warns_with_a_fix(self):
        self.assertEqual(find(self.run_checks(), "data folder")[0].status, doctor.PASS)
        os.chmod(self.home, 0o755)
        c = find(self.run_checks(), "data folder")[0]
        self.assertEqual(c.status, doctor.WARN)
        self.assertIn("chmod 700", c.fix)

    def test_a_missing_folder_warns_and_says_to_run_init(self):
        missing = Path(self.tmp.name) / "not-yet"
        c = find(doctor.run_checks(missing, {}), "data folder")[0]
        self.assertEqual(c.status, doctor.WARN)
        self.assertIn("mahiki init", c.fix)

    @unittest.skipUnless(POSIX, "modes are POSIX only")
    def test_a_world_readable_database_warns(self):
        db = self.home / "users.db"
        db.write_bytes(b"")
        os.chmod(db, 0o644)
        c = find(self.run_checks(), "users.db")
        self.assertEqual(c[0].status, doctor.WARN)


class AdminKeys(Base):
    def test_no_admin_key_is_a_pass(self):
        self.assertEqual(find(self.run_checks({}), "admin key")[0].status, doctor.PASS)

    def test_a_plain_env_admin_key_warns_with_the_file_fix(self):
        c = find(self.run_checks({"MAHIKI_ADMIN_KEY": KEY}), "admin key")[0]
        self.assertEqual(c.status, doctor.WARN)
        self.assertIn("MAHIKI_ADMIN_KEY_FILE", c.fix)

    def test_a_short_env_admin_key_fails(self):
        c = find(self.run_checks({"MAHIKI_ADMIN_KEY": "short"}), "admin key")[0]
        self.assertEqual(c.status, doctor.FAIL)

    def test_both_admin_key_settings_fail(self):
        c = find(self.run_checks({"MAHIKI_ADMIN_KEY": KEY, "MAHIKI_ADMIN_KEY_FILE": "x"}), "admin key")[0]
        self.assertEqual(c.status, doctor.FAIL)

    @unittest.skipUnless(POSIX, "modes are POSIX only")
    def test_a_key_file_readable_by_others_fails_with_the_chmod_fix(self):
        path = self.home / "admin.key"
        path.write_text(KEY, encoding="utf-8")
        os.chmod(path, 0o644)
        c = find(self.run_checks({"MAHIKI_ADMIN_KEY_FILE": str(path)}), "admin key file")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("chmod 600", c.fix)

    @unittest.skipUnless(POSIX, "modes are POSIX only")
    def test_a_good_key_file_passes(self):
        path = self.home / "admin.key"
        path.write_text(KEY, encoding="utf-8")
        os.chmod(path, 0o600)
        self.assertEqual(find(self.run_checks({"MAHIKI_ADMIN_KEY_FILE": str(path)}), "admin key file")[0].status,
                         doctor.PASS)

    def test_a_corrupt_stored_admin_file_fails(self):
        (self.home / "admin.json").write_text("not json", encoding="utf-8")
        c = find(self.run_checks({}), "stored admin key")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("rotate-admin-key", c.fix)


class Tls(Base):
    def test_no_tls_is_a_pass_for_this_machine(self):
        self.assertEqual(find(self.run_checks({}), "TLS")[0].status, doctor.PASS)

    def test_only_one_tls_setting_fails(self):
        self.assertEqual(find(self.run_checks({"MAHIKI_TLS_CERT": "c.pem"}), "TLS")[0].status, doctor.FAIL)

    def test_a_missing_tls_file_fails_with_the_path(self):
        c = find(self.run_checks({"MAHIKI_TLS_CERT": "nope.pem", "MAHIKI_TLS_KEY": "nope.key"}), "TLS")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("nope.pem", c.detail)

    @unittest.skipUnless(OPENSSL, "needs the openssl command")
    def test_a_matching_pair_passes_and_a_mismatched_pair_fails(self):
        def make(name):
            cert, key = self.home / f"{name}.pem", self.home / f"{name}.key"
            subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                            "-keyout", str(key), "-out", str(cert), "-subj", "/CN=mahiki-test"],
                           check=True, capture_output=True)
            return str(cert), str(key)
        a_cert, a_key = make("a")
        b_cert, b_key = make("b")
        good = find(self.run_checks({"MAHIKI_TLS_CERT": a_cert, "MAHIKI_TLS_KEY": a_key}), "TLS")[0]
        bad = find(self.run_checks({"MAHIKI_TLS_CERT": a_cert, "MAHIKI_TLS_KEY": b_key}), "TLS")[0]
        self.assertEqual(good.status, doctor.PASS)
        self.assertEqual(bad.status, doctor.FAIL)
        self.assertIn("make a new certificate", bad.fix)


class Binding(Base):
    def test_a_network_address_without_tls_fails_and_names_the_fix(self):
        c = find(self.run_checks({}, host="192.168.1.20"), "bind address")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("--tls-cert", c.fix)

    def test_a_network_address_with_tls_passes(self):
        env = {"MAHIKI_TLS_CERT": "c", "MAHIKI_TLS_KEY": "k"}
        c = find(self.run_checks(env, host="192.168.1.20", port=0), "bind address")[0]
        self.assertEqual(c.status, doctor.PASS)

    def test_plain_http_by_choice_warns(self):
        c = find(self.run_checks({}, host="192.168.1.20", port=0, accept_plain=True), "bind address")[0]
        self.assertEqual(c.status, doctor.WARN)

    def test_a_port_out_of_range_fails(self):
        self.assertEqual(find(self.run_checks({}, port=99999), "port")[0].status, doctor.FAIL)

    def test_a_port_already_in_use_warns(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            port = s.getsockname()[1]
            c = find(self.run_checks({}, port=port), "port")[0]
        self.assertEqual(c.status, doctor.WARN)
        self.assertIn("--port", c.fix)

    def test_an_address_this_machine_does_not_have_fails(self):
        c = find(self.run_checks({}, host="192.0.2.123", port=8765, accept_plain=True), "port")[0]
        self.assertEqual(c.status, doctor.FAIL)


class Proxies(Base):
    def test_an_invalid_proxy_fails(self):
        self.assertEqual(find(self.run_checks({"MAHIKI_TRUSTED_PROXIES": "nope"}), "trusted proxies")[0].status,
                         doctor.FAIL)

    def test_a_valid_proxy_list_passes(self):
        c = find(self.run_checks({"MAHIKI_TRUSTED_PROXIES": "192.168.1.5, 10.0.0.2"}), "trusted proxies")[0]
        self.assertEqual(c.status, doctor.PASS)


class Packages(Base):
    def test_a_missing_optional_package_warns_with_the_install_line(self):
        with mock.patch.object(doctor.importlib.util, "find_spec", return_value=None):
            c = find(self.run_checks({}), "package PySide6")[0]
        self.assertEqual(c.status, doctor.WARN)
        self.assertEqual(c.fix, "pip install PySide6")

    def test_python_version_check_passes_on_this_interpreter(self):
        self.assertEqual(find(self.run_checks({}), "Python")[0].status, doctor.PASS)


class Databases(Base):
    def test_a_healthy_database_passes(self):
        db = sqlite3.connect(str(self.home / "users.db"))
        db.execute("CREATE TABLE t (x)")
        db.commit()
        db.close()
        self.assertEqual(find(self.run_checks({}), "database users.db")[0].status, doctor.PASS)

    def test_a_damaged_database_fails_with_a_restore_fix(self):
        (self.home / "users.db").write_bytes(b"this is not a database at all" * 200)
        c = find(self.run_checks({}), "database users.db")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("restore", c.fix)

    def test_the_check_does_not_write_to_a_database(self):
        db = sqlite3.connect(str(self.home / "users.db"))
        db.execute("CREATE TABLE t (x)")
        db.commit()
        db.close()
        before = (self.home / "users.db").read_bytes()
        self.run_checks({})
        self.assertEqual((self.home / "users.db").read_bytes(), before)

    def test_a_missing_database_is_not_created(self):
        self.run_checks({})
        self.assertFalse((self.home / "users.db").exists())

    def test_a_tampered_journal_fails(self):
        journal = Journal(self.home / "auth.jsonl")
        journal.append("a", "one")
        journal.append("a", "two")
        lines = (self.home / "auth.jsonl").read_text(encoding="utf-8").splitlines()
        lines[0] = lines[0].replace('"one"', '"changed"')
        (self.home / "auth.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        c = find(self.run_checks({}), "journal auth.jsonl")[0]
        self.assertEqual(c.status, doctor.FAIL)
        self.assertIn("restore", c.fix)

    def test_an_intact_journal_passes(self):
        Journal(self.home / "auth.jsonl", load_key(None, create=True)).append("a", "one")
        self.assertEqual(find(self.run_checks({}), "journal auth.jsonl")[0].status, doctor.PASS)


class Offline(Base):
    def test_the_checks_make_no_network_calls(self):
        with mock.patch("socket.create_connection", side_effect=AssertionError("network")), \
                mock.patch("socket.getaddrinfo", side_effect=AssertionError("network")):
            checks = self.run_checks({})
        self.assertTrue(checks)

    def test_the_module_does_not_import_a_network_client(self):
        source = Path(doctor.__file__).read_text(encoding="utf-8")
        for banned in ("urllib.request", "http.client", "urlopen", "requests", "socket.create_connection"):
            self.assertNotIn(banned, source)


class Output(Base):
    def test_a_failure_gives_exit_code_1_and_the_fix_line(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(self.home), "MAHIKI_ADMIN_KEY": "short"}), \
                redirect_stdout(out):
            code = main(["doctor"])
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out.getvalue())
        self.assertIn("fix:", out.getvalue())

    def test_doctor_creates_nothing_in_an_empty_folder(self):
        empty = Path(self.tmp.name) / "fresh"
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": str(empty)}), redirect_stdout(out):
            main(["doctor"])
        self.assertFalse(empty.exists())


if __name__ == "__main__":
    unittest.main()
