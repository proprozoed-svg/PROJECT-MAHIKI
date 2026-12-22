"""The audit log survives a crash at every point of an append, still catches edits, and all writers share one key."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki import chainlog
from mahiki.chainlog import ChainBroken, ChainLog, verify_log
from mahiki.serverkey import load_key

REPO = Path(__file__).resolve().parent.parent


class Crash(Exception):
    pass


class ChainLogCrash(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "audit.jsonl"
        self.log = ChainLog(self.path)
        for n in range(3):
            self.log.append({"n": n})

    def crash_on_head_write(self, number: int) -> None:
        real, calls = chainlog._write_head, []

        def write(*args, **kw):
            calls.append(1)
            if len(calls) == number:
                raise Crash
            real(*args, **kw)

        with mock.patch.object(chainlog, "_write_head", write), self.assertRaises(Crash):
            self.log.append({"n": "crash"})

    def test_a_crash_before_or_after_the_line_does_not_stop_the_log(self) -> None:
        for number, lines in ((1, 3), (2, 5)):  # before the line is written, then after it
            with self.subTest(number=number):
                self.crash_on_head_write(number)
                self.assertEqual(verify_log(self.path), (True, lines))
                self.log.append({"n": "next"})
                self.assertEqual(verify_log(self.path), (True, lines + 1))

    def test_a_half_written_line_is_set_aside(self) -> None:
        with self.path.open("ab") as fh:
            fh.write(b'{"n": "ha')
        self.log.append({"n": "next"})
        self.assertEqual(verify_log(self.path), (True, 4))
        self.assertIn('{"n": "ha', self.path.with_name("audit.jsonl.torn").read_text())

    def test_a_line_added_or_cut_without_the_key_is_found(self) -> None:
        whole = self.path.read_text()
        last = json.loads(whole.splitlines()[-1])
        body = {"n": "forged", "seq": last["seq"] + 1, "prev": last["digest"]}
        forged = json.dumps({**body, "digest": chainlog._digest(body)}) + "\n"
        for text in (whole + forged, "".join(whole.splitlines(keepends=True)[:-1])):
            self.path.write_text(text)
            self.assertFalse(verify_log(self.path)[0])
            with self.assertRaises(ChainBroken):
                self.log.append({"n": "x"})

    def test_removing_the_head_does_not_hide_a_cut(self) -> None:
        self.path.write_text("".join(self.path.read_text().splitlines(keepends=True)[:2]))
        self.path.with_name("audit.jsonl.head").unlink()
        self.assertFalse(verify_log(self.path)[0])
        with self.assertRaises(ChainBroken):
            self.log.append({"n": "x"})

    def test_a_lost_key_is_not_quietly_replaced(self) -> None:
        with mock.patch.dict(os.environ, {"MAHIKI_AUDIT_KEY": str(Path(self._tmp.name) / "other.key")}):
            with self.assertRaises(OSError):
                self.log.append({"n": "x"})
            self.assertFalse(verify_log(self.path)[0])


class OneKey(unittest.TestCase):
    def test_processes_that_start_together_agree_on_one_key(self) -> None:
        code = "from mahiki.serverkey import load_key; print(load_key('k', 'MAHIKI_TEST_KEY', create=True).hex())"
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "MAHIKI_TEST_KEY": str(Path(d) / "k")}
            procs = [subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env=env, stdout=subprocess.PIPE,
                                      text=True) for _ in range(12)]
            keys = {p.communicate(timeout=30)[0].strip() for p in procs}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(keys, {load_key("k", "MAHIKI_TEST_KEY").hex()})
            self.assertEqual(os.listdir(d), ["k"])  # no temporary key files left behind


if __name__ == "__main__":
    unittest.main()
