import contextlib
import io
import json
from pathlib import Path
import shlex
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

import test_workflow
from claude_codex_workflow.cli import main, parser
from claude_codex_workflow.hooks import context
from claude_codex_workflow.install import install
from claude_codex_workflow.service import call, CoordinationError, dispatch, public


class ContextDietTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened

    def rpc(self, operation, params, **kwargs):
        return public(dispatch(self.manager, {"operation": operation, "params": params}))

    def cli(self, *args):
        with patch("shutil.which", return_value=None), patch("claude_codex_workflow.cli.call", side_effect=self.rpc), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = main([*args, "--router", "router-a"])
        return code, json.loads(out.getvalue())

    def observed(self):
        opened = self.opened()
        code, response = self.cli("sync", opened["worker"]["id"])
        self.assertEqual(code, 0)
        return opened, response["result"]

    def send(self, tid, **kwargs):
        with patch("shutil.which", return_value=None):
            return self.manager.send(tid, "router-a", "Approved work", "owner", **kwargs)

    def human(self, tid, text="New human decision"):
        self.fake.threads[tid]["turns"].append({"id": "human-" + str(len(self.fake.threads[tid]["turns"])), "status": "completed",
            "items": [{"type": "userMessage", "content": [{"type": "text", "text": text}]}]})

    def hook(self, start=False, **data):
        with patch("claude_codex_workflow.hooks.call", side_effect=self.rpc) as calls, contextlib.redirect_stdout(io.StringIO()) as out:
            context({"session_id": "router-a", "cwd": str(self.project), **data}, start=start)
        return json.loads(out.getvalue())["hookSpecificOutput"], calls

    def test_prompt_has_only_dynamic_state_and_one_coordinator_call(self):
        prompt, calls = self.hook()
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(calls.call_args.args[0], "context")
        self.assertLess(len(prompt["additionalContext"]), 100)
        self.assertEqual(self.manager.store.one("SELECT cwd FROM routers WHERE id='router-a'")["cwd"], str(self.project))
        start, calls = self.hook(start=True, source="compact")
        self.assertIn("you are the Router", start["additionalContext"])
        self.assertIn("Stable project entry", start["additionalContext"])
        self.assertIn("Delegate execution to Codex Workers", start["additionalContext"])
        self.assertIn("independent Claude context or the user asks", start["additionalContext"])
        self.assertIn("name the model used", start["additionalContext"])
        self.assertNotIn("No extra Claude teams", start["additionalContext"])
        self.assertNotIn("or extra Claude nested sessions", start["additionalContext"])
        self.assertEqual(calls.call_count, 1)

    def test_each_prompt_refreshes_unread_pending_and_takeover_without_static_rules(self):
        a = self.opened(); tid = a["worker"]["id"]
        self.hook()
        self.manager.store.execute("INSERT INTO interaction_heads VALUES(?,?,?,?,?,?)", ("router-a", tid, 1, 0, 0, None))
        self.manager.store.execute("INSERT INTO interaction_reads VALUES(?,?,?,?,?,?)", ("router-a", tid, "item", "hash", 10, 0))
        self.manager.store.event("external_turn", worker=tid, payload={"turn_id": "new"})
        task = self.manager.store.enqueue(tid, "router-a", "result", "Work", "owner", "model", "effort")
        self.manager.store.finish(task["id"], "READY", "Evidence")
        self.manager.takeover("router-a", [str(self.project)], "owner refinement")
        text = self.hook()[0]["additionalContext"]
        self.assertIn("unread conversation", text)
        self.assertIn("refresh conversation", text)
        self.assertIn(task["id"], text)
        self.assertIn("Active takeover", text)
        self.assertNotIn("codex-delegate", text)

    def test_tokenless_send_after_delivered_sync_dispatches_without_extra_router_sync(self):
        a, _ = self.observed(); tid = a["worker"]["id"]
        task = self.send(tid)
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(task["task_id"])["state"], "RUNNING")

    def test_worker_completion_alone_does_not_force_another_sync(self):
        a, _ = self.observed(); tid = a["worker"]["id"]
        first = self.send(tid); self.manager._schedule_once()
        self.fake.complete(tid, "Verified result")
        self.manager.reconcile(self.manager.store.worker(tid))
        self.manager.review(first["task_id"], "router-a", True, "L2: synthetic result checked")
        second = self.send(tid, key="next")
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(second["task_id"])["state"], "RUNNING")
        self.assertEqual(len(self.fake.started), 2)

    def test_human_steering_inside_managed_turn_blocks_tokenless_send(self):
        a, _ = self.observed(); tid = a["worker"]["id"]
        self.send(tid); self.manager._schedule_once()
        turn = self.fake.threads[tid]["turns"][-1]
        turn.update(status="completed", items=[
            {"type": "userMessage", "content": self.fake.started[-1][1]["input"]},
            {"type": "userMessage", "content": [{"type": "text", "text": "Human correction inside managed turn"}]},
            {"type": "agentMessage", "phase": "final_answer", "text": "Result"}])
        self.fake.threads[tid]["status"] = {"type": "idle"}
        self.manager.reconcile(self.manager.store.worker(tid))
        with self.assertRaises(ValueError) as error:
            self.send(tid, key="next")
        self.assertIn("Human correction inside managed turn", json.dumps(error.exception.details))

    def test_cli_open_delivery_establishes_initial_observation(self):
        self.manager.register_router("router-a", "Router", str(self.project))
        code, response = self.cli("open", "--direction", "Work", "--stream", "work")
        self.assertEqual(code, 0)
        self.assertEqual(self.send(response["result"]["worker"]["id"])["state"], "QUEUED")

    def test_unobserved_or_internal_sync_never_allows_tokenless_send(self):
        a = self.opened(); tid = a["worker"]["id"]
        self.manager.sync(tid, "router-a")
        with self.assertRaises(ValueError):
            self.send(tid)
        self.assertEqual(self.manager.store.rows("SELECT * FROM tasks"), [])

    def test_human_input_returns_delta_and_blind_retry_stays_blocked(self):
        a, _ = self.observed(); tid = a["worker"]["id"]; self.human(tid)
        for _ in range(2):
            code, response = self.cli("send", tid, "--text", "Approved work", "--authorization", "owner")
            self.assertEqual(code, 1)
            view = response["details"]["sync"]
            self.assertIn("New human decision", json.dumps(view))
            self.assertNotIn("_fingerprints", view)
            self.assertIn("sync_token", view)
        self.assertEqual(self.manager.store.rows("SELECT * FROM tasks"), [])
        self.assertEqual(self.send(tid, sync_token=view["sync_token"])["state"], "QUEUED")

    def test_knowledge_and_takeover_changes_require_observation(self):
        a, _ = self.observed(); tid = a["worker"]["id"]
        (self.project / "AGENTS.md").write_text("New approved constraint\n")
        with self.assertRaises(ValueError) as error:
            self.send(tid)
        self.assertIn("AGENTS.md", error.exception.details["sync"]["project_knowledge"])
        self.cli("sync", tid)
        self.manager.takeover("router-a", [str(self.project)], "owner refinement")
        self.manager.takeover("router-a", release=True)
        with self.assertRaises(ValueError) as error:
            self.send(tid)
        self.assertTrue(error.exception.details["sync"]["router_direct_work"])

    def test_input_arriving_between_internal_check_and_queue_blocks_at_dispatch(self):
        a, _ = self.observed(); tid = a["worker"]["id"]; enqueue = self.manager.store.enqueue
        checked, release, result = threading.Event(), threading.Event(), []
        def race(*args, **kwargs):
            checked.set()
            if not release.wait(2):
                raise TimeoutError("test input did not arrive")
            return enqueue(*args, **kwargs)
        def send():
            try:
                result.append(self.send(tid))
            except Exception as error:
                result.append(error)
        with patch.object(self.manager.store, "enqueue", side_effect=race):
            sender = threading.Thread(target=send)
            sender.start()
            try:
                self.assertTrue(checked.wait(2))
                self.human(tid, "Input after internal freshness check")
            finally:
                release.set()
                sender.join(2)
        self.assertFalse(sender.is_alive())
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], dict)
        task = result[0]
        self.manager._schedule_once()
        self.assertIn(self.manager.store.task(task["task_id"])["state"], {"QUEUED", "BLOCKED"})
        if self.manager.store.task(task["task_id"])["state"] == "QUEUED":
            self.assertEqual(self.manager.store.worker(tid)["mode"], "external")
        self.assertEqual(self.fake.started, [])

    def test_stale_delivery_receipt_cannot_roll_back_observation(self):
        a = self.opened(); tid = a["worker"]["id"]
        first = self.rpc("sync", {"router": "router-a", "worker_id": tid})
        self.human(tid)
        second = self.rpc("sync", {"router": "router-a", "worker_id": tid})
        self.rpc("observe_sync", {"router": "router-a", "worker_id": tid, "receipt": second["sync_receipt"]})
        self.rpc("observe_sync", {"router": "router-a", "worker_id": tid, "receipt": first["sync_receipt"]})
        self.assertEqual(self.send(tid)["state"], "QUEUED")

    def test_failed_stdout_does_not_record_observation(self):
        tid = self.opened()["worker"]["id"]
        class Broken:
            def write(self, _): raise BrokenPipeError()
            def flush(self): pass
        with patch("claude_codex_workflow.cli.call", side_effect=self.rpc) as calls, contextlib.redirect_stdout(Broken()):
            self.assertEqual(main(["sync", tid, "--router", "router-a"]), 1)
        self.assertFalse(any(c.args[0] == "observe_sync" for c in calls.call_args_list))
        with self.assertRaises(ValueError):
            self.send(tid)

    def test_partial_sync_does_not_establish_automatic_observation(self):
        tid = self.opened()["worker"]["id"]
        for n in range(10):
            self.human(tid, "Decision " + str(n))
        code, view = self.cli("sync", tid)
        self.assertEqual(code, 0)
        self.assertTrue(view["result"]["history_truncated"])
        with self.assertRaises(ValueError):
            self.send(tid)

    def test_previous_explicit_send_baseline_remains_usable_after_upgrade(self):
        a = self.opened(); tid = a["worker"]["id"]
        self.send(tid, sync_token=a["sync"]["sync_token"])
        self.manager.store.execute("DELETE FROM meta WHERE key LIKE 'sync-observation:%'")
        self.assertEqual(self.send(tid, key="later")["state"], "QUEUED")

    def test_observation_receipts_are_scoped_and_undelivered_changes_still_block(self):
        tid = self.opened()["worker"]["id"]
        view = self.rpc("sync", {"router": "router-a", "worker_id": tid})
        self.human(tid)
        with self.assertRaises(ValueError):
            self.rpc("observe_sync", {"router": "other", "worker_id": tid, "receipt": view["sync_receipt"]})
        self.rpc("observe_sync", {"router": "router-a", "worker_id": tid, "receipt": view["sync_receipt"]})
        with self.assertRaises(ValueError):
            self.send(tid)

    def test_socket_client_retains_structured_freshness_delta(self):
        client = MagicMock()
        details = {"sync": {"sync_token": "fresh", "recent_turns": [{"messages": ["Human correction"]}]}}
        client.recv.return_value = (json.dumps({"ok": False, "error": "Changed", "details": details}) + "\n").encode()
        with patch("claude_codex_workflow.service.socket.socket", return_value=client):
            with self.assertRaises(CoordinationError) as error:
                call("send", {}, root=self.root, autostart=False)
        self.assertEqual(error.exception.details, details)


class CommandsReferenceTests(unittest.TestCase):
    def test_commands_are_packaged_and_session_start_is_not_matcher_restricted(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            result = install(home, "router", True)
            reference = Path(result["release"]) / "skills/claude-codex-router/references/commands.md"
            self.assertTrue(reference.is_file())
            self.assertIn("ai-work control WORKER_ID inactive", reference.read_text())
            settings = json.loads((home / ".claude/settings.json").read_text())
            rows = [row for row in settings["hooks"]["SessionStart"] if any("hook start" in h["command"] for h in row["hooks"])]
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0].get("matcher"))  # Covers startup/resume/clear/compact.

    def test_reference_commands_parse_and_cover_requested_operations(self):
        root = Path(__file__).resolve().parents[1]
        path = root / "skills/claude-codex-router/references/commands.md"
        self.assertTrue(path.is_file())
        text = path.read_text()
        self.assertLessEqual(len(text.splitlines()), 150)
        commands = [line for line in text.splitlines() if line.startswith("ai-work ")]
        cli, covered = parser(), set()
        for line in commands:
            args = shlex.split(line)[1:]
            with self.subTest(command=line):
                cli.parse_args(args)
                covered.add(args[0])
        self.assertTrue({"status", "history", "unread", "steer", "cancel", "workspace", "inspect", "adopt", "takeover", "repair", "control"} <= covered)
        self.assertIn("commands.md", (root / "skills/claude-codex-router/SKILL.md").read_text())
