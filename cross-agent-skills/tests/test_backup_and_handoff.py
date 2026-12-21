import io
import json
import os
import sys
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from agent_guard import cli as guard
from agent_handoff import cli as handoff


class PlainFolderBackup(unittest.TestCase):
    """backup/restore must work with no git at all, e.g. a notes folder or an unpacked project."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self._old_cwd = os.getcwd()
        os.chdir(self.dir)
        (self.dir / "src").mkdir()
        (self.dir / "src" / "a.py").write_text("keep me\n")
        (self.dir / "node_modules").mkdir()
        (self.dir / "node_modules" / "junk.js").write_text("skip\n")

    def tearDown(self):
        os.chdir(self._old_cwd)
        self.tmp.cleanup()

    def test_backup_copies_files_and_skips_heavy_dirs(self):
        dest = guard.backup(self.dir, None, "t")
        self.assertTrue((dest / "untracked" / "src" / "a.py").exists())
        self.assertFalse((dest / "untracked" / "node_modules").exists())

    def test_script_style_delete_is_recoverable(self):
        guard.backup(self.dir, None, "before")
        (self.dir / "src" / "a.py").unlink()  # what a cleanup script might do
        guard.restore(self.dir, None)
        self.assertEqual((self.dir / "src" / "a.py").read_text(), "keep me\n")

    def test_restore_without_force_keeps_newer_file(self):
        guard.backup(self.dir, None, "before")
        (self.dir / "src" / "a.py").write_text("newer\n")
        guard.restore(self.dir, None)
        self.assertEqual((self.dir / "src" / "a.py").read_text(), "newer\n")

    def test_run_wrapper_backs_up_then_runs(self):
        code = guard.main(["run", "--", sys.executable, "-c",
                           "import os; os.remove('src/a.py')"])
        self.assertEqual(code, 0)
        self.assertFalse((self.dir / "src" / "a.py").exists())
        guard.restore(self.dir, None)
        self.assertTrue((self.dir / "src" / "a.py").exists())

    def test_hook_backs_up_risky_command_once_per_cooldown(self):
        payload = json.dumps({"tool_name": "Bash", "cwd": str(self.dir),
                              "tool_input": {"command": "python3 cleanup.py"}})
        with mock.patch("sys.stdin", io.StringIO(payload)):
            self.assertEqual(guard.main(["hook"]), 0)
        with mock.patch("sys.stdin", io.StringIO(payload)):
            self.assertEqual(guard.main(["hook"]), 0)
        hooks = [s for s in guard.list_snapshots(self.dir) if s.name.endswith("-hook-tree")]
        self.assertEqual(len(hooks), 1)


class Handoff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()

    def tearDown(self):
        self.tmp.cleanup()

    def test_manual_save_and_show(self):
        handoff.save(self.dir, "Fix login bug", ["use JWT"], ["auth.py"], "run tests")
        text = handoff.note_path(self.dir).read_text()
        for needle in ["Fix login bug", "use JWT", "auth.py", "run tests", "## Next step"]:
            self.assertIn(needle, text)

    def test_pre_compact_reads_transcript_and_keeps_manual_decisions(self):
        handoff.save(self.dir, "x", ["keep JSON config"], [], "write the migration")
        transcript = self.dir / "t.jsonl"
        lines = [
            {"type": "user", "message": {"role": "user", "content": "Add export button to the report page"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "web/report.py"}}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "web/base.html"}}]}},
        ]
        transcript.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
        payload = json.dumps({"cwd": str(self.dir), "transcript_path": str(transcript),
                              "trigger": "auto"})
        with mock.patch("sys.stdin", io.StringIO(payload)):
            self.assertEqual(handoff.main(["hook", "pre-compact"]), 0)
        text = handoff.note_path(self.dir).read_text()
        self.assertIn("Add export button to the report page", text)
        self.assertIn("web/report.py", text)
        self.assertIn("keep JSON config", text)
        self.assertIn("write the migration", text)
        self.assertIn("pre-compact (auto)", text)

    def test_session_start_prints_note_only_when_present(self):
        payload = json.dumps({"cwd": str(self.dir)})
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(payload)), redirect_stdout(out):
            handoff.main(["hook", "session-start"])
        self.assertEqual(out.getvalue(), "")
        handoff.save(self.dir, "goal here", [], [], "next")
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(payload)), redirect_stdout(out):
            handoff.main(["hook", "session-start"])
        self.assertIn("goal here", out.getvalue())

    def test_unknown_transcript_format_does_not_crash(self):
        path = self.dir / "weird.jsonl"
        path.write_text('{"foo": 1}\n[]\n"x"\n')
        self.assertEqual(handoff.read_transcript(path), ("", []))


if __name__ == "__main__":
    unittest.main()
