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
        for state in ("QUEUED", "RUNNING", "BLOCKED", "INCONCLUSIVE", "CANCELLED"):
            with self.subTest(state=state):
                self.manager.store.execute("UPDATE tasks SET state=? WHERE id=?", (state, task))
                with self.assertRaises(ValueError):
                    self.manager.review(task, "router-a", False, "Not a FAILED confirmation")
        self.manager.store.execute("UPDATE tasks SET state='READY' WHERE id=?", (task,))
        self.assertEqual(self.manager.review(task, "router-a", False, "Revise completed work")["state"], "REJECTED")
        self.assertEqual(self.manager.review(task, "router-a", True, "Rechecked completed work")["state"], "ACCEPTED")
