import argparse
import contextlib
import io
from pathlib import Path
import tomllib
import unittest

import test_workflow
from claude_codex_workflow import __version__
from claude_codex_workflow.cli import parser


class RouterSkillContractTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_workflow.WorkflowTests.send

    def skill(self):
        return (Path(__file__).resolve().parents[1] / "skills/claude-codex-router/SKILL.md").read_text()

    def test_queued_revision_cancels_before_resync_and_only_replacement_dispatches(self):
        path = Path(__file__).resolve().parents[1] / "skills/claude-codex-router/references/commands.md"
        procedure = path.read_text().split("## 修改尚未运行的排队任务", 1)[1].split("## ", 1)[0]
        self.assertLess(procedure.index("cancel TASK_ID"), procedure.index("sync WORKER_ID"))
        self.assertLess(procedure.index("sync WORKER_ID"), procedure.index("send"))
        opened = self.opened()
        tid = opened["worker"]["id"]
        old = self.send(opened)
        self.manager.cancel(old["task_id"], "router-a")
        fresh = self.manager.sync(tid, "router-a")
        replacement = self.manager.send(tid, "router-a", "Revised authorized outcome", "approved change", fresh["sync_token"])
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(old["task_id"])["state"], "CANCELLED")
        self.assertEqual(self.manager.store.task(replacement["task_id"])["state"], "RUNNING")
        self.assertEqual(len(self.fake.started), 1)
        self.assertIn("Revised authorized outcome", self.fake.started[0][1]["input"][0]["text"])

    def test_skill_directs_to_actual_subcommand_help_instead_of_guessing(self):
        text = self.skill()
        self.assertIn("ai-work <cmd> --help", text)
        self.assertIn("do not guess", text)
        cli = parser()
        commands = next(a.choices for a in cli._actions if isinstance(a, argparse._SubParsersAction))
        for command in commands:
            with self.subTest(command=command), contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as result:
                    cli.parse_args([command, "--help"])
                self.assertEqual(result.exception.code, 0)
                self.assertIn("usage:", output.getvalue())

    def test_package_versions_match_current_changelog_entry(self):
        root = Path(__file__).resolve().parents[1]
        version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        self.assertEqual(__version__, version)
        heading = next(line for line in (root / "CHANGELOG.md").read_text().splitlines()
                       if line.startswith("## ") and line.split()[1] != "Unreleased")
        self.assertEqual(heading.split()[1], version)
