import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from claude_codex_workflow.cli import main
from claude_codex_workflow.hooks import context, watch
from claude_codex_workflow.manager import Manager
from claude_codex_workflow.service import dispatch
from claude_codex_workflow.store import Store
from test_workflow import FakeNative


# Frozen, unmodified 0.4.0 Store from b60e54e. No Git history is needed to run
# rollback regressions from an exported snapshot or shallow checkout.
spec = importlib.util.spec_from_file_location("claude_codex_workflow._store_0_4_0",
                                              Path(__file__).parent / "fixtures/store_0_4_0.py")
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)


class InactiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "AGENTS.md").write_text("Keep approved behavior.\n")
        self.native = FakeNative()
        self.m = Manager(self.root / "state", client=self.native)
        self.addCleanup(self.m.close)
        self.m.register_router("r", "Router", str(self.project))

    def request(self, operation, **params):
        return dispatch(self.m, {"operation": operation, "params": {"router": "r", **params}})

    def open(self, stream="main", **params):
        with patch("shutil.which", return_value=None):
            return self.m.open("r", "Router", str(self.project), stream, stream=stream, **params)

    def control(self, tid, mode=None, **params):
        return self.request("control", worker_id=tid, mode=mode, **params)

    def send(self, opened):
        with patch("shutil.which", return_value=None):
            return self.m.send(opened["worker"]["id"], "r", "Approved work", "owner", opened["sync"]["sync_token"])

    def test_deactivate_and_reactivate_preserve_identity_context_and_unpin(self):
        a = self.open(); tid = a["worker"]["id"]
        self.native.threads[tid]["turns"].append({"id": "prior", "status": "completed", "items": [{"type": "agentMessage", "text": "Retained context"}]})
        self.control(tid, pinned=True)
        state = self.control(tid, "inactive")
        self.assertEqual(state["mode"], "inactive")
        self.assertFalse(state["pinned"])
        self.assertTrue(state["inactive"])
        restored = self.control(tid, "automatic")
        self.assertEqual(restored["mode"], "automatic")
        self.assertFalse(restored["inactive"])
        self.assertEqual(len(self.native.threads), 1)
        self.assertEqual(self.native.threads[tid]["turns"][0]["id"], "prior")

    def test_control_cli_accepts_inactive_and_automatic(self):
        tid = self.open()["worker"]["id"]
        with patch("claude_codex_workflow.cli.call", side_effect=lambda op, p: dispatch(self.m, {"operation": op, "params": p})):
            for mode in ["inactive", "automatic"]:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = main(["control", tid, mode, "--router", "r"])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out.getvalue())["result"]["mode"], mode)

    def test_deactivate_rejects_stored_and_native_active_turns(self):
        tid = self.open()["worker"]["id"]
        self.m.store.execute("UPDATE workers SET active_turn='known' WHERE id=?", (tid,))
        with self.assertRaisesRegex(ValueError, "active|pending"):
            self.control(tid, "inactive")
        self.m.store.execute("UPDATE workers SET active_turn=NULL WHERE id=?", (tid,))
        self.native.threads[tid]["status"] = {"type": "active"}
        with self.assertRaisesRegex(ValueError, "active"):
            self.control(tid, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "automatic")

    def test_deactivate_rejects_each_pending_task_state(self):
        a = self.open(); tid = a["worker"]["id"]; task = self.send(a)
        for state in ["QUEUED", "DISPATCHING", "RUNNING"]:
            with self.subTest(state=state):
                self.m.store.execute("UPDATE tasks SET state=? WHERE id=?", (state, task["task_id"]))
                with self.assertRaisesRegex(ValueError, "pending"):
                    self.control(tid, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "automatic")

    def test_manual_paused_foreign_and_nonformal_cannot_be_deactivated(self):
        tid = self.open()["worker"]["id"]
        for mode in ["manual", "paused"]:
            self.control(tid, mode)
            with self.assertRaisesRegex(ValueError, "human control"):
                self.control(tid, "inactive")
        with self.assertRaisesRegex(ValueError, "Different Router"):
            self.request("control", worker_id=tid, router="other", mode="inactive")
        for kind in ["personal", "temp"]:
            self.m.store.register(kind, kind, "r", kind, str(self.project))
            with self.assertRaisesRegex(ValueError, "formal"):
                self.control(kind, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "paused")

    def test_unavailable_native_state_does_not_deactivate_or_unpin(self):
        tid = self.open()["worker"]["id"]; self.control(tid, pinned=True)
        with patch.object(self.native, "request", side_effect=TimeoutError("unavailable")):
            with self.assertRaises(TimeoutError):
                self.control(tid, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "automatic")
        self.assertTrue(self.m.store.worker(tid)["pinned"])

    def test_unknown_native_status_and_concurrent_turn_refuse_deactivation(self):
        tid = self.open()["worker"]["id"]; original = self.native.request
        with patch.object(self.native, "request", return_value={"thread": {"id": tid}}):
            with self.assertRaisesRegex(ValueError, "confirm native idle"):
                self.control(tid, "inactive")
        def started_during_read(method, params):
            result = original(method, params)
            if method == "thread/read":
                self.m.on_event({"method": "turn/started", "params": {"threadId": tid, "turn": {"id": "human"}}})
            return result
        with patch.object(self.native, "request", side_effect=started_during_read):
            with self.assertRaisesRegex(ValueError, "active turn"):
                self.control(tid, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "automatic")

    def test_deactivate_refuses_unresolved_reload_and_legacy_workspace_for_safe_rollback(self):
        tid = self.open()["worker"]["id"]
        self.m.store.execute("INSERT INTO meta VALUES(?,?)", ("path-reload:" + tid, "{}"))
        with self.assertRaisesRegex(ValueError, "pending path repair"):
            self.control(tid, "inactive")
        self.m.store.execute("DELETE FROM meta WHERE key=?", ("path-reload:" + tid,))
        self.m.store.execute("UPDATE worker_projects SET workspace='legacy' WHERE worker=?", (tid,))
        with self.assertRaisesRegex(ValueError, "workspace"):
            self.control(tid, "inactive")
        self.assertEqual(self.m.store.worker(tid)["mode"], "automatic")

    def test_list_default_query_all_and_released_remains_separate(self):
        active = self.open("active")["worker"]["id"]
        inactive = self.open("inactive")["worker"]["id"]; self.control(inactive, "inactive")
        released = self.open("released")["worker"]["id"]; self.control(released, "released")
        self.m.store.register("foreign", "worker", "other", "inactive", str(self.project))
        self.assertEqual([r["id"] for r in self.request("list")], [active])
        found = self.request("list", query="inactive")
        self.assertEqual([(r["id"], r["mode"]) for r in found], [(inactive, "inactive")])
        rows = self.request("list", include_released=True)
        self.assertEqual({r["id"] for r in rows}, {active, inactive, released})
        self.assertEqual(self.request("list", query="released"), [])
        self.assertEqual(self.request("list", include_released=True, query="released")[0]["mode"], "released")

    def test_hook_filters_before_limit_and_shows_only_owned_inactive_count(self):
        active = [self.open(str(n))["worker"]["id"] for n in range(10)]
        hidden = [self.open("hidden-" + str(n))["worker"]["id"] for n in range(3)]
        for tid in hidden:
            self.control(tid, "inactive")
        self.m.store.register("foreign", "worker", "other", "Foreign", str(self.project))
        self.m.store.execute("UPDATE workers SET mode='released',inactive=1 WHERE id='foreign'")
        def rpc(op, p):
            return dispatch(self.m, {"operation": op, "params": p})
        with patch("claude_codex_workflow.hooks.call", side_effect=rpc) as calls, contextlib.redirect_stdout(io.StringIO()) as out:
            context({"session_id": "r", "cwd": str(self.project)})
        text = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("另有 3 个 inactive，可用 list --query 查找", text)
        for tid in active:
            self.assertIn("=" + tid + " (", text)
        for tid in hidden:
            self.assertNotIn("=" + tid + " (", text)
        self.assertEqual([c.args[0] for c in calls.call_args_list], ["context"])

    def test_open_reactivates_same_stream_and_does_not_create_or_retier(self):
        a = self.open(); tid = a["worker"]["id"]; self.control(tid, "inactive")
        with patch.object(self.native, "request", wraps=self.native.request) as native:
            b = self.open(tier="easy")
        self.assertEqual(b["worker"]["id"], tid)
        self.assertTrue(b["reactivated"])
        self.assertEqual(b["worker"]["mode"], "automatic")
        self.assertEqual(b["worker"]["tier"], "hard")
        self.assertIn("sync_token", b["sync"])
        self.assertFalse(any(c.args[0] == "thread/start" for c in native.call_args_list))
        self.assertTrue(any(c.args[0] == "thread/resume" for c in native.call_args_list))
        self.assertNotEqual(self.open("new-stream")["worker"]["id"], tid)

    def test_open_refuses_ambiguous_active_and_inactive_legacy_streams(self):
        a = self.open(); self.control(a["worker"]["id"], "inactive")
        self.m.store.register("duplicate", "worker", "r", "Duplicate", str(self.project), stream="main")
        with self.assertRaisesRegex(ValueError, "Multiple"):
            self.open()
        self.assertEqual(len(self.native.threads), 1)

    def test_send_and_steer_reject_before_native_calls_with_reactivation_command(self):
        a = self.open(); tid = a["worker"]["id"]; self.control(tid, "inactive")
        with patch.object(self.native, "request", side_effect=AssertionError("No inactive dispatch I/O")):
            for send in [lambda: self.send(a), lambda: self.m.steer(tid, "r", "old", "Correction", "owner")]:
                with self.assertRaisesRegex(ValueError, "ai-work control " + tid + " automatic"):
                    send()

    def test_inactive_cannot_be_pinned_or_silently_adopted(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "inactive")
        for mode, pin in [(None, True), ("inactive", True), ("manual", None), ("paused", None)]:
            with self.assertRaises(ValueError):
                self.control(tid, mode, pinned=pin)
        with self.assertRaisesRegex(ValueError, "automatic"):
            self.m.adopt(tid, "r", "Router")
        self.assertEqual(self.m.store.worker(tid)["mode"], "inactive")

    def test_background_recovery_events_scan_and_watch_ignore_inactive(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "inactive")
        task = self.m.store.enqueue(tid, "r", "history", "Historical work", "owner", "model", "effort")
        self.m.store.finish(task["id"], "READY", "Retained evidence")
        # An interrupted old repair marker must not cause background reload.
        self.m.store.execute("INSERT INTO meta VALUES(?,?)", ("path-reload:" + tid, "{}"))
        before = self.m.store.worker(tid)
        with patch.object(self.native, "request", side_effect=AssertionError("Inactive must not be polled")) as native:
            self.m.recover(); self.m._schedule_once()
            self.assertEqual(self.m.idle_blockers(), [])
            self.m.on_event({"method": "turn/started", "params": {"threadId": tid, "turn": {"id": "human"}}})
            self.assertEqual(native.call_count, 0)
        self.assertEqual(self.m.store.worker(tid), before)
        with patch.dict("os.environ", {"CCW_HOME": str(self.root / "state")}), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(watch({"session_id": "r"}), 0)
        self.assertIsNone(self.m.store.task(task["id"])["notified"])
        self.assertEqual(self.request("result", task_id=task["id"])["result"], "Retained evidence")
        self.assertEqual(self.request("inbox")[0]["id"], task["id"])
        self.assertEqual(self.request("inbox", active_only=True), [])
        self.assertEqual(self.request("inbox", active_only=True, with_prompt=True), [])
        self.assertEqual(self.request("inbox", with_prompt=True)[0]["prompt"], "Historical work")
        self.assertEqual(self.request("review", task_id=task["id"], accepted=True, note="L2: evidence checked")["state"], "ACCEPTED")

    def test_late_queued_record_is_not_polled_or_expired_while_inactive(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "inactive")
        # Unsupported direct legacy writes must not restart background tracking.
        task = self.m.store.enqueue(tid, "r", "late", "Work", "owner", "model", "effort")
        self.m.store.execute("UPDATE tasks SET queue_deadline=1 WHERE id=?", (task["id"],))
        with patch.object(self.native, "request", side_effect=AssertionError("No inactive polling")) as native:
            self.m._schedule_once()
            self.assertEqual(native.call_count, 0)
        self.assertEqual(self.m.store.task(task["id"])["state"], "QUEUED")

    def test_idle_cleanup_excludes_inactive_even_if_a_legacy_resource_remains(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "inactive")
        task = self.m.store.enqueue(tid, "r", "history", "Work", "owner", "model", "effort")
        self.m.store.finish(task["id"], "READY", "Evidence")
        self.m.store.decide(task["id"], "r", True, "L2: accepted")
        self.m.store.execute("INSERT INTO workspaces VALUES(?,?,?,?,?,?,?,?,?,?)",
                             ("legacy", "r", str(self.project), str(self.project), str(self.project / "legacy"), "branch", "base", "IN_USE", tid, 1))
        with patch.object(self.m, "workspace") as cleanup, \
                patch("claude_codex_workflow.manager.time.monotonic", return_value=self.m.last_cleanup + 31):
            self.m._schedule_once()
        self.assertEqual(cleanup.call_count, 0)

    def test_failed_reactivation_keeps_inactive_and_never_creates_replacement(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "inactive")
        with patch.object(self.native, "request", side_effect=TimeoutError("resume unavailable")):
            with self.assertRaises(TimeoutError):
                self.control(tid, "automatic")
        self.assertEqual(self.m.store.worker(tid)["mode"], "inactive")
        self.assertEqual(len(self.native.threads), 1)

    def test_released_still_requires_adopt_and_does_not_reactivate_via_open(self):
        tid = self.open()["worker"]["id"]; self.control(tid, "released")
        with self.assertRaisesRegex(ValueError, "adopt"):
            self.control(tid, "automatic")
        self.assertNotEqual(self.open()["worker"]["id"], tid)
        self.assertEqual(self.m.store.worker(tid)["mode"], "released")


class InactiveStoreCompatibilityTests(unittest.TestCase):
    def test_fresh_schema_and_migration_from_actual_0_4_0_preserve_existing_modes(self):
        for existing in [False, True]:
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as root:
                if existing:
                    with legacy.Store(root) as old:
                        for mode in ["automatic", "paused", "released"]:
                            old.register(mode, "worker", "r", mode, root, stream=mode)
                            old.execute("UPDATE workers SET mode=? WHERE id=?", (mode, mode))
                        self.assertNotIn("inactive", {r["name"] for r in old.rows("PRAGMA table_info(workers)")})
                with Store(root) as new:
                    self.assertEqual(new.one("SELECT value FROM meta WHERE key='schema'")["value"], "1")
                    self.assertIn("inactive", {r["name"] for r in new.rows("PRAGMA table_info(workers)")})
                    for row in new.rows("SELECT id FROM workers"):
                        self.assertEqual(new.worker(row["id"])["mode"], row["id"])
                        self.assertFalse(new.worker(row["id"])["inactive"])

    def test_actual_0_4_0_store_can_read_write_and_roundtrip_new_inactive_registry(self):
        with tempfile.TemporaryDirectory() as root:
            with Store(root) as new:
                new.register("sleeping", "worker", "r", "Sleeping", root, stream="sleeping")
                new.execute("UPDATE workers SET mode='released',inactive=1 WHERE id='sleeping'")
                self.assertEqual(new.worker("sleeping")["mode"], "inactive")
            with legacy.Store(root) as old:
                self.assertEqual(old.worker("sleeping")["mode"], "released")
                self.assertEqual(old.roster("r"), [])
                self.assertEqual(old.rows("SELECT id FROM workers WHERE mode!='released'"), [])
                old.register("new-after-rollback", "worker", "r", "New", root, stream="new")
                old.execute("UPDATE workers SET pinned=1 WHERE id='new-after-rollback'")
                task = old.enqueue("new-after-rollback", "r", "old-task", "Work", "owner", "model", "effort")
                old.finish(task["id"], "READY", "Rollback write")
            with Store(root) as new:
                self.assertEqual(new.worker("sleeping")["mode"], "inactive")
                self.assertFalse(new.worker("new-after-rollback")["inactive"])
                self.assertEqual(new.task(task["id"])["result"], "Rollback write")
                # An explicit old-version adopt writes mode=automatic. The old
                # marker must not silently override that direct control decision.
                new.execute("UPDATE workers SET mode='automatic' WHERE id='sleeping'")
                self.assertFalse(new.worker("sleeping")["inactive"])
                self.assertEqual(new.worker("sleeping")["mode"], "automatic")


if __name__ == "__main__":
    unittest.main()
