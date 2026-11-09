import tempfile
import unittest
from pathlib import Path

from claude_codex_workflow.install import END, START, block, install


class InstallMarkerTests(unittest.TestCase):
    def test_unbalanced_or_nested_markers_are_rejected_instead_of_appended(self):
        for text in ("old entry\n" + END, START + "\nold entry", END + "\nold entry\n" + START,
                     START + "\n" + START + "\nold entry\n" + END + "\n" + END,
                     END + "\n" + START + "\ncurrent entry\n" + END):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "[Mm]alformed|[Uu]nbalanced"):
                block(text, "new entry")

    def test_balanced_replacement_is_idempotent_and_preserves_other_namespaces(self):
        outside = "keep\n<!-- end SSH compatibility -->\n<!-- SSH compatibility -->\n"
        text = outside + START + "\nold entry\n" + END + "\n"
        result = block(text, "new entry")
        self.assertTrue(result.startswith(outside))
        self.assertEqual(result.count(START), 1)
        self.assertEqual(result.count(END), 1)
        self.assertNotIn("old entry", result)
        self.assertEqual(block(result, "new entry"), result)

    def test_apply_rejects_orphan_before_any_installation_target_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            for rel in (".agents/global", ".local/bin", ".claude", ".codex"):
                (home / rel).mkdir(parents=True, exist_ok=True)
            (home / ".agents/global/shared.md").write_text("shared\n")
            codex = home / ".agents/global/codex.md"
            codex.write_text("keep advisor\nold entry\n" + END + "\n")
            (home / ".local/bin/agents-sync").write_text("must not run")
            (home / ".claude/CLAUDE.md").write_text("preserve Claude rules\n")
            (home / ".codex/AGENTS.md").write_text("preserve generated output\n")
            before = {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}
            with self.assertRaisesRegex(ValueError, "[Mm]alformed|[Uu]nbalanced"):
                install(home, "both", True)
            after = {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}
            self.assertEqual(before, after)
            self.assertFalse((home / ".local/share/claude-codex-workflow").exists())
