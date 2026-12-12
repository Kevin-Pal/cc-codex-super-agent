import contextlib
import io
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from claude_codex_workflow import friction
from claude_codex_workflow.cli import main
from claude_codex_workflow.hooks import guard
from claude_codex_workflow.install import install, uninstall
from claude_codex_workflow.manager import Manager

import test_workflow


class FrictionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "state"
        self.project = self.root.parent / "project"
        self.project.mkdir()
        friction.set_monitor(self.root)

    def claude_event(self, identity, event="PreToolUse", router="router-a", **fields):
        return {"session_id": router, "tool_use_id": identity, "tool_name": "Bash", "cwd": str(self.project),
                "hook_event_name": event, **fields}

    def count(self, identity, event="PreToolUse", **fields):
        friction.record_claude(self.root, self.claude_event(identity, event, **fields))

    def read_side(self, side="claude", **filters):
        return friction.stats(self.root, side=side, **filters)["sides"][side]

    def rows(self, sql):
        with contextlib.closing(sqlite3.connect(self.root / friction.DATABASE)) as db:
            return db.execute(sql).fetchall()

    def cli(self, *args):
        with patch.dict(os.environ, {"CCW_HOME": str(self.root), "CCW_ROUTER_ID": "other-router"}), \
                patch("claude_codex_workflow.cli.call", side_effect=AssertionError("stats used the daemon")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            code = main(["stats", *args])
        return code, json.loads(output.getvalue())

    def test_failure_classifications_and_no_error_text_on_disk(self):
        identifier = str(UUID(int=42))
        private_path = "/synthetic/private/folder/unshared.py"
        private_command = "ai-work send --file SECRET_REQUEST_CONTENT"
        cases = [
            ("Bash", "Exit code 1\n[Errno 1] Operation not permitted", "sandbox"),
            ("Bash", "Exit code 1\nRead-only file system", "sandbox"),
            ("Bash", "Exit code 17\nUnexpected failure", "bash-exit"),
            ("Bash", "Exit code 2\nusage: ai-work send\naio: error: invalid choice", "cli-usage"),
            ("Edit", "String to replace not found in file.", "edit-match"),
            ("Edit", "Found 2 matches of the string to replace, but replace_all is false.", "edit-match"),
            ("Bash", json.dumps({"ok": False, "error": f"Worker is inactive; restore {identifier} in {private_path} with code 999"}), "ai-work"),
            ("Read", "SECRET_RAW_OUTPUT", "other"),
        ]
        for i, (tool, error, category) in enumerate(cases):
            with self.subTest(category=category, tool=tool):
                self.assertEqual(friction.classify_error(tool, error, private_command)[0], category)
                self.count(f"call-{i}", "PostToolUseFailure", tool_name=tool, error=error,
                           tool_input={"command": private_command})
        result = self.read_side()
        self.assertEqual((result["calls"], result["errors"], result["error_rate"]), (8, 8, 1.0))
        summaries = [row["summary"] for row in result["top_errors"]]
        self.assertIn("worker is inactive", summaries)
        self.assertIn("old string not found", summaries)
        self.assertIn("old string not unique", summaries)
        for secret in (identifier, private_path, "999", "SECRET_REQUEST_CONTENT", "SECRET_RAW_OUTPUT"):
            self.assertNotIn(secret.encode(), (self.root / friction.DATABASE).read_bytes())
        self.assertTrue(all(len(summary) <= 120 for summary in summaries))

    def test_attempt_and_outcomes_are_deduplicated_in_either_order(self):
        self.count("ok", tool_name="Read")
        self.count("ok", tool_name="Read")
        self.count("out-of-order", "PostToolUseFailure", error="Exit code 1")
        self.count("out-of-order")
        self.count("logical", tool_input={"command": "ai-work status worker"})
        self.count("logical", "PostToolUse", tool_input={"command": "ai-work status worker"},
                   tool_response={"stdout": '{"ok":false,"error":"Unknown Worker: private id"}', "stderr": ""})
        self.count("logical", "PostToolUseFailure", error="Exit code 1")
        self.count("denied", "PermissionDenied", reason="private classifier text")
        self.count("denied")
        self.assertEqual(self.read_side()["by_category"], {"ai-work": 1, "bash-exit": 1, "permission-denied": 1})
        self.assertEqual((self.read_side()["calls"], self.read_side()["errors"]), (4, 3))

    def test_guard_denials_keep_existing_output_and_record_reason(self):
        code = self.project / "new.py"
        checks = [
            ("Edit", {"file_path": str(code)}, "code-write", None),
            ("Bash", {"command": "codex exec private prompt"}, "retired-path", None),
            ("Edit", {"file_path": str(code)}, "state-unreadable", ValueError("private database error")),
        ]
        for tool, inputs, reason, failure in checks:
            data = self.claude_event(reason, tool_name=tool, tool_input=inputs)
            if failure:
                (self.root / "state.sqlite3").touch()
            with patch.dict(os.environ, {"CCW_HOME": str(self.root)}), \
                    patch("claude_codex_workflow.hooks.Store", side_effect=failure), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(guard(data), 0)
            self.assertEqual(json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
            friction.record_claude(self.root, data)
        result = self.read_side()
        self.assertEqual((result["calls"], result["errors"]), (3, 3))
        self.assertEqual({row["summary"] for row in result["top_errors"]}, set(friction.GUARD_REASONS))
        self.assertNotIn(b"private database error", (self.root / friction.DATABASE).read_bytes())

    def test_failed_metrics_write_cannot_change_guard_output(self):
        data = self.claude_event("guard", tool_input={"command": "codex exec private"})
        with patch("claude_codex_workflow.friction.record_claude", side_effect=OSError("unwritable")), \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(guard(data), 0)
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_native_completed_tools_by_worker_with_dedup_and_redaction(self):
        manager = Manager(self.root, client=test_workflow.FakeNative())
        self.addCleanup(manager.close)
        manager.register_router("router-a", "Router", str(self.project))
        with patch("shutil.which", return_value=None):
            worker = manager.open("router-a", "Router", str(self.project), "Test", kind="temp")["worker"]["id"]
        items = [
            {"id": "exec-ok", "type": "commandExecution", "status": "completed", "exitCode": 0},
            {"id": "exec-failed", "type": "commandExecution", "status": "completed", "exitCode": 1,
             "command": "PRIVATE_COMMAND", "aggregatedOutput": "[Errno 1] Operation not permitted /private/path"},
            {"id": "native-failed", "type": "commandExecution", "status": "failed"},
            {"id": "edit-failed", "type": "fileChange", "status": "failed", "changes": [{"diff": "PRIVATE_PATCH"}]},
            {"id": "edit-ok", "type": "fileChange", "status": "completed", "changes": []},
            {"id": "ignored", "type": "webSearch", "status": "failed"},
        ]
        for item in items:
            for _ in range(2):
                manager.on_event({"method": "item/completed", "params": {"threadId": worker, "turnId": "turn", "item": item}})
        self.assertEqual(self.read_side("codex")["by_category"], {"command-failed": 1, "file-change": 1, "sandbox": 1})
        self.assertEqual((self.read_side("codex")["calls"], self.read_side("codex")["errors"]), (5, 3))
        self.assertEqual(self.rows("SELECT DISTINCT worker FROM daily"), [(worker,)])
        for raw in (b"PRIVATE_COMMAND", b"PRIVATE_PATCH", b"/private/path", b"exec-failed"):
            self.assertNotIn(raw, (self.root / friction.DATABASE).read_bytes())
        (self.root / friction.MONITOR).write_text("1\n")
        manager.on_event({"method": "item/completed", "params": {"threadId": worker, "turnId": "new-turn", "item": items[0]}})
        self.assertEqual(self.read_side("codex")["calls"], 5)

    def test_daily_aggregation_filters_and_prunes_only_receipts(self):
        now = int(time.time())
        with patch("claude_codex_workflow.friction.time.time", return_value=now - 5 * friction.DAY_SECONDS):
            for i in range(20):
                self.count(f"old-{i}")
        with patch("claude_codex_workflow.friction.time.time", return_value=now):
            for i in range(50):
                self.count(f"new-{i}")
            self.count("router-b", "PostToolUseFailure", router="router-b", error="Exit code 3")
            self.assertEqual(self.read_side(days=1, router="router-a")["calls"], 50)
            self.assertEqual(self.read_side(days=6, router="router-a")["calls"], 70)
            self.assertEqual(self.read_side(days=1, router="router-b")["errors"], 1)
            self.assertEqual(self.rows("SELECT count(*) FROM receipts"), [(51,)])
            self.assertEqual(self.rows("SELECT count(*) FROM daily"), [(4,)])
            path = self.root / friction.DATABASE
            before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(self.root.iterdir()))
            code, result = self.cli("--router", "router-a", "--days", "6", "--side", "claude")
            self.assertEqual(code, 0)
            self.assertEqual(result["result"]["sides"]["claude"]["calls"], 70)
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, sorted(self.root.iterdir())), before)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_expiry_stops_hooks_and_renewal_restores_counts(self):
        first_expiry = friction.monitor_expiry(self.root)
        with patch("claude_codex_workflow.friction.time.time", return_value=first_expiry - 1):
            self.count("before")
        with patch("claude_codex_workflow.friction.time.time", return_value=first_expiry):
            self.count("expired", "PostToolUseFailure", error="Exit code 1")
            expired = self.cli()[1]["result"]["monitor"]
            self.assertEqual((expired["status"], expired["remaining_days"]), ("expired", 0))
            self.assertTrue(expired["expires_at"].endswith("Z"))
            self.assertEqual(self.read_side()["calls"], 1)
            self.assertEqual(self.cli("--renew", "--days", "91")[0], 1)
            self.assertEqual(self.cli("--renew", "--router", "router-a")[0], 1)
            self.assertEqual(friction.monitor_expiry(self.root), first_expiry)
            code, result = self.cli("--renew", "--days", "2")
            self.assertEqual(code, 0)
            active = result["result"]["monitor"]
            self.assertEqual((active["status"], active["remaining_days"]), ("active", 2))
            self.count("after")
            self.assertEqual(self.read_side()["calls"], 2)
            self.assertEqual(self.cli("--renew")[1]["result"]["monitor"]["remaining_days"], 30)

    def test_stats_without_monitor_or_db_is_read_only(self):
        (self.root / friction.MONITOR).unlink()
        code, result = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(result["result"]["monitor"], {"status": "expired", "expires_at": None, "remaining_days": 0})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_async_entry_is_silent_for_bad_input_and_broken_storage(self):
        program = Path(friction.__file__)
        command = [sys.executable, str(program), str(self.root)]
        env = {**os.environ, "CCW_HOME": str(self.root)}
        (self.root / friction.DATABASE).write_bytes(b"not a sqlite file")
        for payload in ("not json", json.dumps(self.claude_event("failing io"))):
            result = subprocess.run(command, env=env, input=payload, text=True, capture_output=True, check=True)
            self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_install_starts_monitor_once_and_preserves_existing_hooks(self):
        home = self.root.parent / "fake-home"
        settings = home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        unrelated = {"hooks": [{"type": "command", "command": "keep"}]}
        settings.write_text(json.dumps({"hooks": {"PostToolUseFailure": [unrelated]}}))
        state = home / ".local/state/claude-codex-workflow"
        install(home, "router")
        self.assertFalse((state / friction.MONITOR).exists())
        install(home, "router", True)
        self.assertEqual(friction.stats(state)["monitor"]["remaining_days"], 30)
        hooks = json.loads(settings.read_text())["hooks"]
        self.assertEqual(hooks["PostToolUseFailure"][0], unrelated)
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied"):
            telemetry, = [row for row in hooks[event] if row["hooks"][0].get("async")]
            self.assertEqual(telemetry.get("matcher"), "Bash|PowerShell" if event == "PostToolUse" else None)
            command = shlex.split(telemetry["hooks"][0]["command"])
            self.assertTrue(Path(command[1]).is_file())
            self.assertEqual(Path(command[2]), state)
        (state / friction.MONITOR).write_text("1\n")
        self.assertTrue(install(home, "router", True)["unchanged"])
        self.assertEqual(friction.monitor_expiry(state), 1)
        uninstall(home, True)
        self.assertEqual(json.loads(settings.read_text())["hooks"], {"PostToolUseFailure": [unrelated]})
        self.assertEqual(friction.monitor_expiry(state), 1)
