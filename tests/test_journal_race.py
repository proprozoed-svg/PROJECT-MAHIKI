"""Regression: concurrent writers must not drop lines or fork the journal chain (db attack-audit finding)."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.journal import Journal, verify

ROOT = Path(__file__).resolve().parent.parent
PER_THREAD = 150
THREADS = 8


class ThreadRaceTests(unittest.TestCase):
    def _run_threads(self, journals):
        errors = []

        def worker(j, n):
            try:
                for i in range(PER_THREAD):
                    j.append(f"u{n}", "chat", task_id=f"{n}-{i}")
            except Exception as exc:  # a lost or failed write must fail the test
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(journals[n % len(journals)], n)) for n in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return errors

    def test_one_shared_journal_keeps_every_line_and_the_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            errors = self._run_threads([Journal(path)])
            self.assertEqual(errors, [])
            ok, count = verify(path)
            self.assertTrue(ok, "chain broke under threads")
            self.assertEqual(count, THREADS * PER_THREAD)

    def test_separate_journal_objects_on_one_file_do_not_fork(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            journals = [Journal(path) for _ in range(THREADS)]  # each one read the tail once, at start
            errors = self._run_threads(journals)
            self.assertEqual(errors, [])
            ok, count = verify(path)
            self.assertTrue(ok, "separate writers forked the chain")
            self.assertEqual(count, THREADS * PER_THREAD)
            seqs = [json.loads(line)["seq"] for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(seqs, list(range(1, THREADS * PER_THREAD + 1)))


class ProcessRaceTests(unittest.TestCase):
    def test_writers_in_separate_processes_keep_every_line(self):
        script = (
            "import sys; sys.path.insert(0, %r)\n"
            "from mahiki.journal import Journal\n"
            "j = Journal(sys.argv[1])\n"
            "for i in range(60): j.append('p' + sys.argv[2], 'chat', task_id=str(i))\n"
        ) % str(ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.jsonl"
            procs = [subprocess.Popen([sys.executable, "-c", script, str(path), str(n)]) for n in range(4)]
            for p in procs:
                self.assertEqual(p.wait(timeout=120), 0)
            ok, count = verify(path)
            self.assertTrue(ok, "processes forked the chain")
            self.assertEqual(count, 4 * 60)


if __name__ == "__main__":
    unittest.main()
