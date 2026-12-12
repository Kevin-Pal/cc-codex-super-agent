import argparse
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_codex_workflow import cli
from claude_codex_workflow.service import dispatch
import test_workflow


class SandboxDiagnosticTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown

    def entries(self):
        choices = next(a.choices for a in cli.parser()._actions if isinstance(a, argparse._SubParsersAction))
        commands = sorted(set(choices) - {"daemon", "hook", "install", "uninstall"})
        return [prefix + " " + name + ("" if name in {"doctor", "stats"} else " *")
                for prefix in ("ai-work", str(self.root / ".local/bin/ai-work")) for name in commands]

    def settings(self, entries):
        path = self.root / ".claude/settings.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"sandbox": {"excludedCommands": entries}, "unrelated": "preserve"}))
        return path

    def doctor(self):
        with patch("pathlib.Path.home", return_value=self.root), patch("shutil.which", return_value=None):
            return dispatch(self.manager, {"operation": "doctor"})

    def test_every_router_cli_command_has_both_forms_and_never_suggests_management_commands(self):
        path = self.settings([])
        before = path.read_bytes()
        result = self.doctor()
        self.assertEqual(result["sandbox_exemptions_status"], "missing")
        self.assertEqual(set(result["sandbox_exemptions_missing"]), set(self.entries()))
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("sandbox.excludedCommands", result["sandbox_exemptions_recommendation"])
        self.assertFalse(any(" " + name in entry for name in ("daemon", "hook", "install", "uninstall")
                             for entry in result["sandbox_exemptions_missing"]))

    def test_complete_scoped_entries_are_ok_and_read_only(self):
        path = self.settings([*self.entries(), "unrelated-command *"])
        before = path.read_bytes()
        result = self.doctor()
        self.assertEqual(result["sandbox_exemptions_status"], "ok")
        self.assertEqual(result["sandbox_exemptions_missing"], [])
        self.assertEqual(path.read_bytes(), before)

    def test_interaction_gaps_are_reported_for_both_forms(self):
        missing = [x for x in self.entries() if any(" " + name + " *" in x for name in ("status", "history", "unread"))]
        self.settings([x for x in self.entries() if x not in missing])
        self.assertEqual(set(self.doctor()["sandbox_exemptions_missing"]), set(missing))

    def test_short_name_does_not_cover_absolute_path_or_argumentless_entry_cover_arguments(self):
        self.settings([x for x in self.entries() if x.startswith("ai-work ") and x != "ai-work status *"] + ["ai-work status"])
        missing = self.doctor()["sandbox_exemptions_missing"]
        self.assertIn("ai-work status *", missing)
        self.assertIn(str(self.root / ".local/bin/ai-work") + " status *", missing)
        self.assertNotIn("ai-work doctor", missing)

    def test_existing_broad_prefix_is_recognized_but_never_recommended(self):
        self.settings(["ai-work *", str(self.root / ".local/bin/ai-work") + " *"])
        self.assertEqual(set(self.doctor()["sandbox_exemptions_missing"]),
                         {"ai-work stats", str(self.root / ".local/bin/ai-work") + " stats"})

    def test_stats_exemption_is_exact_for_read_only_use(self):
        expected = {"ai-work stats", str(self.root / ".local/bin/ai-work") + " stats"}
        self.settings([entry + " *" if entry in expected else entry for entry in self.entries()])
        self.assertEqual(set(self.doctor()["sandbox_exemptions_missing"]), expected)

    def test_missing_unreadable_or_invalid_settings_are_unknown_without_failing_doctor(self):
        result = self.doctor()
        self.assertEqual(result["sandbox_exemptions_status"], "unknown")
        self.assertIsNone(result["sandbox_exemptions_missing"])
        path = self.settings([])
        for data in ("bad json", "[]", '{"sandbox": []}', '{"sandbox": {"excludedCommands": [1]}}'):
            with self.subTest(data=data):
                path.write_text(data)
                self.assertEqual(self.doctor()["sandbox_exemptions_status"], "unknown")
        with patch.object(Path, "read_text", side_effect=PermissionError("not readable")):
            self.assertEqual(self.doctor()["sandbox_exemptions_status"], "unknown")

    def test_cli_registry_drives_diagnostics_for_future_subcommands(self):
        self.settings(self.entries())
        with patch.object(cli, "ROUTER_COMMANDS", (*cli.ROUTER_COMMANDS, "future-action")):
            missing = self.doctor()["sandbox_exemptions_missing"]
        self.assertEqual(set(missing), {"ai-work future-action *", str(self.root / ".local/bin/ai-work") + " future-action *"})
