"""Tests for MAHIKI_ADMIN_KEY_FILE: the admin key read from a file with strict permissions."""
import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.__main__ import main
from mahiki.admin_key import read_admin_key_file

KEY = "adm_key_file_test_1234567890abc"
POSIX = os.name != "nt"


def write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    if POSIX:
        os.chmod(path, mode)
    return path


@unittest.skipUnless(POSIX, "mode and owner checks are POSIX only")
class Permissions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_0600_file_owned_by_us_is_read_and_trimmed(self):
        path = write(self.dir / "key", KEY + "\n", 0o600)
        self.assertEqual(read_admin_key_file(path), KEY)

    def test_a_file_readable_by_others_is_refused(self):
        path = write(self.dir / "key", KEY, 0o644)
        with self.assertRaises(ValueError) as err:
            read_admin_key_file(path)
        self.assertIn("readable by others", str(err.exception))

    def test_a_group_readable_file_is_refused(self):
        path = write(self.dir / "key", KEY, 0o640)
        with self.assertRaises(ValueError):
            read_admin_key_file(path)

    def test_a_file_owned_by_another_user_is_refused(self):
        path = write(self.dir / "key", KEY, 0o600)
        with mock.patch("mahiki.admin_key.os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ValueError) as err:
                read_admin_key_file(path)
        self.assertIn("owned by the user", str(err.exception))


class Reading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_missing_file_is_refused(self):
        with self.assertRaises(ValueError) as err:
            read_admin_key_file(self.dir / "nope")
        self.assertIn("not found", str(err.exception))

    def test_an_empty_file_is_refused(self):
        path = write(self.dir / "key", "  \n", 0o600 if POSIX else 0o666)
        with self.assertRaises(ValueError) as err:
            read_admin_key_file(path)
        self.assertIn("empty", str(err.exception))


class ServeCommand(unittest.TestCase):
    """The serve command refuses before it binds anything, so these return at once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def serve(self, env):
        base = {"MAHIKI_HOME": str(self.dir / "home"), "MAHIKI_ADMIN_KEY": "", "MAHIKI_ADMIN_KEY_FILE": ""}
        base.update(env)
        out = io.StringIO()
        with mock.patch.dict(os.environ, base), redirect_stdout(out):
            code = main(["serve", "--port", "0"])
        return code, out.getvalue()

    def test_the_file_and_the_env_key_together_are_refused(self):
        path = write(self.dir / "key", KEY, 0o600 if POSIX else 0o666)
        code, text = self.serve({"MAHIKI_ADMIN_KEY_FILE": str(path), "MAHIKI_ADMIN_KEY": KEY})
        self.assertEqual(code, 2)
        self.assertIn("not both", text)

    def test_a_missing_key_file_is_refused(self):
        code, text = self.serve({"MAHIKI_ADMIN_KEY_FILE": str(self.dir / "missing")})
        self.assertEqual(code, 2)
        self.assertIn("not found", text)

    def test_a_short_key_in_the_file_is_refused(self):
        path = write(self.dir / "key", "short", 0o600 if POSIX else 0o666)
        code, text = self.serve({"MAHIKI_ADMIN_KEY_FILE": str(path)})
        self.assertEqual(code, 2)
        self.assertIn("20 characters", text)

    @unittest.skipUnless(POSIX, "mode check is POSIX only")
    def test_a_world_readable_key_file_is_refused_at_serve(self):
        path = write(self.dir / "key", KEY, 0o644)
        code, text = self.serve({"MAHIKI_ADMIN_KEY_FILE": str(path)})
        self.assertEqual(code, 2)
        self.assertIn("readable by others", text)


if __name__ == "__main__":
    unittest.main()


class CliRobustness(unittest.TestCase):
    """Bad inputs at the command line end with a message and an exit code, never a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv, stdin_text=""):
        import sys
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MAHIKI_HOME": self.tmp.name, "MAHIKI_KEY": ""}), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin_text)), redirect_stdout(out):
            code = main(argv)
        return code, out.getvalue()

    def test_a_port_out_of_range_is_refused(self):
        code, text = self.run_cli(["serve", "--port", "99999"])
        self.assertEqual(code, 2)
        self.assertIn("0 to 65535", text)

    def test_an_address_that_cannot_be_bound_is_refused_with_a_message(self):
        code, text = self.run_cli(["serve", "--host", "192.0.2.123", "--accept-plain-http", "--port", "0"])
        self.assertEqual(code, 2)
        self.assertIn("cannot listen", text)

    def test_chat_with_no_key_input_returns_cleanly(self):
        self.run_cli(["adduser", "Dana"])
        with mock.patch("mahiki.__main__.getpass.getpass", side_effect=EOFError):
            code, text = self.run_cli(["chat", "--user", "Dana"])
        self.assertEqual(code, 1)
        self.assertIn("No key given", text)
