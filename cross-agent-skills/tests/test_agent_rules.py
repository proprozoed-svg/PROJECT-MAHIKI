import tempfile
import unittest
from pathlib import Path

from agent_rules import cli as rules


class AgentRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_init_creates_template_and_all_copies(self):
        self.assertEqual(rules.main(["--root", str(self.root), "init"]), 0)
        self.assertTrue((self.root / "AGENTS.md").exists())
        for rel in ["CLAUDE.md", "GEMINI.md", ".github/copilot-instructions.md",
                    ".cursor/rules/agents.mdc"]:
            self.assertTrue((self.root / rel).exists(), rel)
        self.assertIn("Edit AGENTS.md", (self.root / "CLAUDE.md").read_text())
        self.assertTrue((self.root / ".cursor/rules/agents.mdc").read_text().startswith("---\n"))

    def test_sync_check_detects_stale_then_clean(self):
        self.write("AGENTS.md", "# Rules\n- one\n")
        self.assertEqual(rules.main(["--root", str(self.root), "sync", "--check"]), 1)
        self.assertEqual(rules.main(["--root", str(self.root), "sync"]), 0)
        self.assertEqual(rules.main(["--root", str(self.root), "sync", "--check"]), 0)
        self.write("AGENTS.md", "# Rules\n- two\n")
        self.assertEqual(rules.main(["--root", str(self.root), "sync", "--check"]), 1)

    def test_doctor_flags_misnamed_file_and_stale_copy(self):
        self.write("Agent.md", "# Rules\n")
        self.write("AGENTS.md", "# Rules\n- run `pytest`\n")
        self.write("CLAUDE.md", "old copy")
        self.assertEqual(rules.main(["--root", str(self.root), "doctor"]), 1)

    def test_doctor_warns_on_missing_path_but_passes(self):
        self.write("AGENTS.md", "# Rules\n- edit `src/missing_module.py` carefully\n")
        rules.main(["--root", str(self.root), "sync"])
        self.assertEqual(rules.main(["--root", str(self.root), "doctor"]), 0)  # warnings only

    def test_doctor_ok_when_clean(self):
        self.write("src/real.py", "x = 1\n")
        self.write("AGENTS.md", "# Rules\n- edit `src/real.py`\n")
        rules.main(["--root", str(self.root), "sync"])
        self.assertEqual(rules.main(["--root", str(self.root), "doctor"]), 0)

    def test_doctor_errors_when_agents_md_missing(self):
        self.assertEqual(rules.main(["--root", str(self.root), "doctor"]), 1)


if __name__ == "__main__":
    unittest.main()
