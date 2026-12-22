"""Journal under real concurrency: two processes and several threads append to one file.
Every record must be present, and the hash chain must verify end to end."""
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.journal import Journal, verify

ROOT = str(Path(__file__).resolve().parents[1])
WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from mahiki.journal import Journal
j = Journal(sys.argv[2])
tag = sys.argv[3]
for i in range(int(sys.argv[4])):
    j.append(tag, "tick", count=i)
"""


class TwoProcesses(unittest.TestCase):
    def test_two_processes_writing_1000_lines_each_keep_one_intact_chain(self):
        with tempfile.TemporaryDirectory() as root:
            path = str(Path(root) / "auth.jsonl")
            procs = [subprocess.Popen([sys.executable, "-c", WRITER, ROOT, path, tag, "1000"])
                     for tag in ("alpha", "beta")]
            for p in procs:
                self.assertEqual(p.wait(timeout=300), 0)
            ok, count = verify(path)
            self.assertTrue(ok, f"chain broken after record {count}")
            self.assertEqual(count, 2000)
            lines = Path(path).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2000)
            self.assertEqual(sum('"who": "alpha"' in ln for ln in lines), 1000)
            self.assertEqual(sum('"who": "beta"' in ln for ln in lines), 1000)


class ManyThreads(unittest.TestCase):
    def test_threads_with_their_own_journal_objects_keep_one_intact_chain(self):
        with tempfile.TemporaryDirectory() as root:
            path = str(Path(root) / "auth.jsonl")
            errors = []

            def work(tag):
                try:
                    j = Journal(path)
                    for i in range(200):
                        j.append(tag, "tick", count=i)
                except Exception as exc:  # pragma: no cover - reported below
                    errors.append(exc)

            threads = [threading.Thread(target=work, args=(f"t{n}",)) for n in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=300)
            self.assertEqual(errors, [])
            ok, count = verify(path)
            self.assertTrue(ok, f"chain broken after record {count}")
            self.assertEqual(count, 800)


if __name__ == "__main__":
    unittest.main()
