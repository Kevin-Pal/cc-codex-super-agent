import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from claude_codex_workflow.install import COMMON, END, SHARED, START, entry, install, uninstall


class GlobalEntryInstallTests(unittest.TestCase):
    def test_upgrade_replaces_role_blocks_in_place_without_changing_outside_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            prefix = "# My rules\n\nKeep this Unicode preference: 中文.  \n\n"
            suffix = "\n\n## Personal notes\nKeep this trailing space. \n\n\n"
            originals = {}
            for role, relative in [("router", ".claude/CLAUDE.md"), ("worker", ".codex/AGENTS.md")]:
                target = home / relative
                target.parent.mkdir(parents=True)
                originals[target] = prefix + START + "\nPrevious installed entry\n" + END + suffix
                target.write_text(originals[target])
            install(home, "both", True)
            for role, relative in [("router", ".claude/CLAUDE.md"), ("worker", ".codex/AGENTS.md")]:
                target = home / relative
                expected = prefix + START + "\n" + entry(role).rstrip() + "\n" + END + suffix
                self.assertEqual(target.read_bytes(), expected.encode())
                self.assertEqual(target.read_text().count(START), 1)
            self.assertTrue(install(home, "both", True)["unchanged"])
            uninstall(home, True)
            for target, original in originals.items():
                self.assertEqual(target.read_bytes(), original.encode())

    def test_generated_source_chain_preserves_other_sections_and_worker_block_surroundings(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            for relative in [".agents/global", ".local/bin", ".codex"]:
                (home / relative).mkdir(parents=True, exist_ok=True)
            shared = home / ".agents/global/shared.md"
            codex = home / ".agents/global/codex.md"
            generated = home / ".codex/AGENTS.md"
            prefix = "# My source\n\n## Keep before\nExact unrelated text.  \n\n"
            middle = "## Keep between\nAnother unchanged section.\n\n"
            suffix = "## Keep after\nPreserve this too. \n\n"
            shared_before = prefix + "## 用户与分工\nOld roles\n\n" + middle + "## 协作通用规则（两个 agent 都遵守）\nOld policy\n\n" + suffix
            codex_before = prefix + START + "\nOld Worker entry\n" + END + "\n\n" + suffix
            shared.write_text(shared_before)
            codex.write_text(codex_before)
            generated.write_text("Original generated output\n")
            helper = home / ".local/bin/agents-sync"
            helper.write_text("#!/bin/sh\ncat \"$AGENTS_SYNC_HOME/.agents/global/shared.md\" \"$AGENTS_SYNC_HOME/.agents/global/codex.md\" > \"$AGENTS_SYNC_HOME/.codex/AGENTS.md\"\n")
            helper.chmod(0o755)
            with patch.dict(os.environ, {"AGENTS_SYNC_HOME": str(home)}):
                install(home, "worker", True)
                self.assertEqual(shared.read_text(), shared_before + START + "\n" + SHARED + "\n\n" + COMMON.rstrip() + "\n" + END + "\n")
                self.assertEqual(codex.read_text(), prefix + START + "\n" + entry("worker").rstrip() + "\n" + END + "\n\n" + suffix)
                self.assertEqual(generated.read_text(), shared.read_text() + codex.read_text())
                self.assertTrue(install(home, "worker", True)["unchanged"])
                uninstall(home, True)
            self.assertEqual(shared.read_text(), shared_before)
            self.assertEqual(codex.read_text(), codex_before)
            self.assertEqual(generated.read_text(), "Original generated output\n")
