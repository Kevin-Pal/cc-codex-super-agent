import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import test_workflow
from claude_codex_workflow.hooks import context, watch
from claude_codex_workflow.service import dispatch
from claude_codex_workflow.store import TERMINAL


class FailedReviewTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_workflow.WorkflowTests.send

    def failed(self):
        opened = self.opened()
        task = self.send(opened)
        self.manager._dispatch(self.manager.store.task(task["task_id"]))
        self.manager.store.finish(task["task_id"], "FAILED", result="Native failure evidence", error="model at capacity")
        return opened, task["task_id"]

    def test_reject_acknowledges_failure_once_and_retains_evidence_and_native_occupancy(self):
        opened, tid = self.failed()
        worker = opened["worker"]["id"]
        active = self.manager.store.worker(worker)["active_turn"]
        result = self.manager.review(tid, "router-a", False, "Observed capacity failure; retry as a new task later")
        self.assertEqual(result["state"], "DISMISSED")
        self.assertIn("DISMISSED", TERMINAL)
        stored = self.manager.store.task(tid)
        self.assertEqual(stored["result"], "Native failure evidence")
        self.assertEqual(stored["error"], "model at capacity")
        self.assertEqual(self.manager.store.worker(worker)["active_turn"], active)
        events = self.manager.store.rows("SELECT payload FROM events WHERE task=? AND kind='review'", (tid,))
        self.assertEqual(len(events), 1)
        self.assertEqual(json.loads(events[0]["payload"])["previous_state"], "FAILED")
        with self.assertRaises(ValueError):
            self.manager.review(tid, "router-a", False, "Repeated confirmation")
        with self.assertRaises(ValueError):
            self.manager.review(tid, "router-a", True, "Cannot accept an acknowledged failure")
        self.assertEqual(len(self.manager.store.rows("SELECT seq FROM events WHERE task=? AND kind='review'", (tid,))), 1)

    def test_failure_accept_empty_note_and_wrong_router_are_refused(self):
        opened, tid = self.failed()
        for router, accepted, note in (("router-a", True, "Cannot accept a failure"),
                                       ("router-a", False, " "), ("router-a", False, None),
                                       ("another-router", False, "Not my task")):
            with self.subTest(router=router, accepted=accepted, note=note), self.assertRaises(ValueError):
                self.manager.review(tid, router, accepted, note)
        self.assertEqual(self.manager.store.task(tid)["state"], "FAILED")
        self.assertEqual(self.manager.store.rows("SELECT seq FROM events WHERE task=? AND kind='review'", (tid,)), [])

    def test_inbox_context_and_wakeup_stop_listing_acknowledged_failure(self):
        opened, tid = self.failed()
        def rpc(operation, params, **kwargs):
            return dispatch(self.manager, {"operation": operation, "params": params})
        data = {"session_id": "router-a", "cwd": str(self.project)}
        with patch("claude_codex_workflow.hooks.call", side_effect=rpc), contextlib.redirect_stdout(io.StringIO()) as out:
            context(data)
        self.assertIn(tid + ":FAILED", out.getvalue())
        rpc("review", {"task_id": tid, "router": "router-a", "accepted": False, "note": "Capacity failure acknowledged"})
        self.assertEqual(rpc("inbox", {"router": "router-a"}), [])
        with patch("claude_codex_workflow.hooks.call", side_effect=rpc), contextlib.redirect_stdout(io.StringIO()) as out:
            context(data)
        self.assertNotIn("Pending review:", out.getvalue())
        with patch.dict(os.environ, {"CCW_HOME": str(self.root / "state"), "CCW_WATCH_SECONDS": "0"}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(watch(data), 0)
        self.assertEqual(err.getvalue(), "")

    def test_nonfailure_review_semantics_remain_separate(self):
        opened = self.opened()
        task = self.send(opened)["task_id"]
        for state in ("QUEUED", "RUNNING", "CANCELLED"):
            with self.subTest(state=state):
                self.manager.store.execute("UPDATE tasks SET state=? WHERE id=?", (state, task))
                with self.assertRaises(ValueError):
                    self.manager.review(task, "router-a", False, "Not a FAILED confirmation")
        self.manager.store.execute("UPDATE tasks SET state='READY' WHERE id=?", (task,))
        self.assertEqual(self.manager.review(task, "router-a", False, "Revise completed work")["state"], "REJECTED")
        self.assertEqual(self.manager.review(task, "router-a", True, "Rechecked completed work")["state"], "ACCEPTED")

    def test_withheld_tasks_can_be_dismissed_without_native_access(self):
        opened = self.opened()
        worker = opened["worker"]["id"]
        for state in ("BLOCKED", "INCONCLUSIVE"):
            with self.subTest(state=state):
                task = self.send(opened, key=state)["task_id"]
                self.manager.store.finish(task, state, result="Partial evidence", error="Reason")
                if state == "BLOCKED":
                    self.manager.store.execute("UPDATE workers SET mode='released' WHERE id=?", (worker,))
                # The second case independently checks an unloaded, automatic Worker.
                before = self.manager.inbox("router-a")
                self.assertIn(task, [row["id"] for row in before])
                with patch.object(self.fake, "request", side_effect=AssertionError("No native call")):
                    result = self.manager.review(task, "router-a", False, "Checked the existing evidence")
                self.assertEqual(result["state"], "DISMISSED")
                self.assertEqual(result["previous_state"], state)
                if state == "INCONCLUSIVE":
                    self.assertIn("side effects", result["warning"])
                self.assertEqual(self.manager.inbox("router-a"), [])
                self.assertEqual(self.manager.store.task(task)["result"], "Partial evidence")
                self.assertEqual(self.manager.store.task(task)["error"], "Reason")
                row = self.manager.store.one("SELECT payload FROM events WHERE task=? AND kind='review'", (task,))
                self.assertEqual(json.loads(row["payload"])["previous_state"], state)
                self.manager.store.execute("UPDATE workers SET mode='automatic' WHERE id=?", (worker,))

    def test_withheld_tasks_refuse_acceptance_and_empty_note(self):
        opened = self.opened()
        for state in ("BLOCKED", "INCONCLUSIVE"):
            task = self.send(opened, key=state)["task_id"]
            self.manager.store.finish(task, state)
            with self.subTest(state=state):
                with self.assertRaisesRegex(ValueError, "verdict reject"):
                    self.manager.review(task, "router-a", True, "Cannot accept this")
                with self.assertRaisesRegex(ValueError, "nonempty note"):
                    self.manager.review(task, "router-a", False, " \t")
                self.assertEqual(self.manager.store.task(task)["state"], state)

    def test_cancel_inactive_terminal_tasks_reports_error_and_dismissal_path(self):
        opened = self.opened()
        for state in ("BLOCKED", "INCONCLUSIVE", "FAILED", "ACCEPTED"):
            with self.subTest(state=state):
                task = self.send(opened, key=state)["task_id"]
                before = self.manager.store.finish(task, state, error="Original evidence")
                if state == "BLOCKED":
                    self.manager.store.execute("UPDATE workers SET mode='released' WHERE id=?", (before["worker"],))
                with patch.object(self.fake, "request", side_effect=AssertionError("No native call")):
                    with self.assertRaisesRegex(ValueError, f"Task already {state}; nothing to cancel") as error:
                        self.manager.cancel(task, "router-a")
                if state != "ACCEPTED":
                    self.assertIn("review", str(error.exception))
                    self.assertIn("--verdict reject --note", str(error.exception))
                self.assertEqual(self.manager.store.task(task), before)
                self.manager.store.execute("UPDATE workers SET mode='automatic' WHERE id=?", (before["worker"],))

    def test_dismissed_unfinished_turn_keeps_restart_guard_and_late_result(self):
        opened = self.opened()
        worker = opened["worker"]["id"]
        task = self.send(opened)["task_id"]
        self.manager._dispatch(self.manager.store.task(task))
        self.manager.store.finish(task, "BLOCKED", error="Deadline")
        self.manager.review(task, "router-a", False, "Check output separately")
        self.assertTrue(any(row["worker"] == worker for row in self.manager.idle_blockers()))
        self.fake.complete(worker, "Late output")
        self.manager.reconcile(self.manager.store.worker(worker))
        self.assertEqual(self.manager.store.task(task)["state"], "DISMISSED")
        self.assertEqual(self.manager.store.task(task)["result"], "Late output")
        self.assertEqual(self.manager.idle_blockers(), [])

    def expire_running(self):
        opened = self.opened()
        task = self.send(opened)["task_id"]
        store = self.manager.store
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["run_seconds"], 45 * 60)
        store.execute("UPDATE tasks SET deadline=1 WHERE id=?", (task,))
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["state"], "BLOCKED")
        store.execute("UPDATE tasks SET notified=2 WHERE id=?", (task,))
        return opened["worker"]["id"], task

    def test_deadline_then_completion_notifies_again_and_allows_review_once(self):
        worker, task = self.expire_running()
        store = self.manager.store
        with self.assertRaises(ValueError):
            self.manager.review(task, "router-a", True, "early")
        self.fake.complete(worker, "Real answer")
        self.manager._schedule_once()
        ready = store.task(task)
        self.assertEqual((ready["state"], ready["result"], ready["error"], ready["notified"]),
                         ("READY", "Real answer", None, None))
        self.manager._schedule_once()
        events = store.rows("SELECT * FROM events WHERE task=? AND kind='result' ORDER BY seq", (task,))
        self.assertEqual([json.loads(row["payload"])["state"] for row in events], ["BLOCKED", "READY"])
        self.manager.review(task, "router-a", True, "checked")
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["state"], "ACCEPTED")

    def test_upgraded_deadline_with_already_recorded_late_answer(self):
        worker, task = self.expire_running()
        self.manager.store.execute("UPDATE tasks SET result='Late' WHERE id=?", (task,))
        self.fake.complete(worker, "Late")
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(task)["state"], "READY")

    def test_deadline_does_not_promote_partial_error_or_interrupted_output(self):
        worker, task = self.expire_running()
        self.fake.complete(worker, "partial")
        turn = self.fake.threads[worker]["turns"][-1]
        for status, phase, error in (("failed", None, None), ("interrupted", None, None),
                                     ("completed", "commentary", None), ("completed", None, "failed")):
            with self.subTest(status=status, phase=phase, error=error):
                turn.update(status=status, error=error)
                turn["items"][0]["phase"] = phase
                self.manager._schedule_once()
                self.assertEqual(self.manager.store.task(task)["state"], "BLOCKED")

    def test_dismissing_expired_turn_wins_over_late_answer(self):
        worker, task = self.expire_running()
        self.manager.review(task, "router-a", False, "Explicit closure")
        self.fake.complete(worker)
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(task)["state"], "DISMISSED")

    def test_other_blocked_reason_is_never_promoted(self):
        worker, task = self.expire_running()
        self.manager.store.execute("UPDATE tasks SET error='different reason' WHERE id=?", (task,))
        self.fake.complete(worker)
        self.manager._schedule_once()
        self.assertEqual(self.manager.store.task(task)["state"], "BLOCKED")

    def test_late_stored_final_answer_wins_over_cached_progress(self):
        worker, task = self.expire_running()
        self.fake.complete(worker, "verified output")
        turn = self.fake.threads[worker]["turns"][-1]
        turn["items"][0]["phase"] = "final_answer"
        self.manager.completed[turn["id"]] = {**turn, "items": [
            {"type": "agentMessage", "phase": "commentary", "text": "still working"}]}
        self.manager._schedule_once()
        row = self.manager.store.task(task)
        self.assertEqual((row["state"], row["result"]), ("READY", "verified output"))

    def test_watch_cannot_acknowledge_new_ready_as_old_deadline(self):
        worker, task = self.expire_running()
        store = self.manager.store
        store.execute("UPDATE tasks SET notified=NULL WHERE id=?", (task,))
        execute = type(store).execute
        observed = []

        def race(watcher, query, args=()):
            if query.startswith("UPDATE tasks SET notified"):
                if not observed:
                    self.fake.complete(worker)
                    self.manager.reconcile(store.worker(worker))
                observed.append(store.task(task)["state"])
            return execute(watcher, query, args)

        with patch.dict(os.environ, {"CCW_HOME": str(store.root), "CCW_WATCH_SECONDS": "0"}), \
                patch.object(type(store), "execute", race), contextlib.redirect_stderr(io.StringIO()) as out:
            self.assertEqual(watch({"session_id": "router-a"}), 2)
        self.assertEqual(observed, ["READY", "READY"])
        self.assertIn(task + " (READY)", out.getvalue())
        self.assertNotIn("BLOCKED", out.getvalue())

    def test_temp_keeps_default_budget_and_accepts_late_completion_event(self):
        opened = self.opened(kind="temp")
        worker = opened["worker"]["id"]
        task = self.send(opened)["task_id"]
        store = self.manager.store
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["run_seconds"], 45 * 60)
        store.execute("UPDATE tasks SET deadline=1 WHERE id=?", (task,))
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["state"], "BLOCKED")
        self.fake.complete(worker)
        turn = self.fake.threads[worker]["turns"][-1]
        self.manager.on_event({"method": "turn/completed", "params": {"threadId": worker, "turn": turn}})
        self.manager._schedule_once()
        self.assertEqual(store.task(task)["state"], "READY")
        self.manager.review(task, "router-a", True, "inspected")
        self.assertEqual(store.task(task)["state"], "ACCEPTED")
