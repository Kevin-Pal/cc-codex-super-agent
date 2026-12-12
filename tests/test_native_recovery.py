import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_workflow


class NativeRecoveryTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_workflow.WorkflowTests.send

    def task(self, **options):
        opened = self.opened(**options)
        task = self.send(opened)["task_id"]
        self.assertTrue(self.manager._dispatch(self.manager.store.task(task)))
        worker = self.manager.store.worker(opened["worker"]["id"])
        return worker, self.manager.store.task(task)

    def recover_turn(self, worker, root, *, rollout=True, marker=False, trigger="daemon_recovery"):
        thread = self.fake.threads[worker["id"]]
        turn_id = f"turn-{len(thread['turns']) + 10}"
        turn = {"id": turn_id, "rootTurnId": root, "status": "inProgress", "items": []}
        if marker:
            turn["items"] = [{"type": "userMessage", "content": [{"type": "text", "text":
                '<codex_internal_context source="daemon_recovery">\nResume work.\n</codex_internal_context>'}]}]
        thread["turns"].append(turn)
        thread["status"] = {"type": "active"}
        if rollout:
            codex = self.root / "codex"
            home = patch.dict(os.environ, {"CODEX_HOME": str(codex)})
            home.start()
            self.addCleanup(home.stop)
            path = codex / "sessions" / ("rollout-test-" + worker["id"] + ".jsonl")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as out:
                out.write(json.dumps({"type": "event_msg", "payload": {
                    "type": "task_started", "turn_id": turn_id, "root_turn_id": root,
                    "turn_attribution": {"turn_id": turn_id, "root_turn_id": root, "turn_trigger": trigger}
                }}) + "\n")
            thread["path"] = str(path)
        return turn

    def reconcile(self, worker):
        self.manager.reconcile(self.manager.store.worker(worker["id"]))

    def events(self, kind):
        return [json.loads(r["payload"]) for r in self.manager.store.rows(
            "SELECT payload FROM events WHERE kind=? ORDER BY seq", (kind,))]

    def test_interrupted_then_recovery_restores_task_and_finishes_with_recovery_output(self):
        worker, task = self.task()
        thread = self.fake.threads[worker["id"]]
        thread["turns"][0]["status"] = "interrupted"
        thread["status"] = {"type": "idle"}
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"])["state"], "CANCELLED")
        recovery = self.recover_turn(worker, task["turn"])
        self.reconcile(worker)
        resumed = self.manager.store.task(task["id"])
        self.assertEqual((resumed["state"], resumed["turn"], resumed["deadline"]),
                         ("RUNNING", recovery["id"], task["deadline"]))
        self.assertEqual(self.manager.store.worker(worker["id"])["active_turn"], recovery["id"])
        self.fake.complete(worker["id"], "Recovered final output")
        self.reconcile(worker)
        self.reconcile(worker)
        done = self.manager.store.task(task["id"])
        self.assertEqual((done["state"], done["result"]), ("READY", "Recovered final output"))
        self.assertEqual(self.manager.store.worker(worker["id"])["mode"], "automatic")
        self.assertEqual(self.events("external_turn"), [])
        self.assertEqual(len(self.events("native_recovery_turn")), 1)
        self.assertEqual([e["state"] for e in self.events("result")], ["CANCELLED", "READY"])
        self.assertEqual(self.manager.sync(worker["id"], worker["router"])["external_turn_ids"], [])

    def test_recovery_observed_before_root_abort_preserves_managed_input(self):
        worker, task = self.task()
        baseline = self.manager.sync(worker["id"], worker["router"])["sync_token"]
        recovery = self.recover_turn(worker, task["turn"], rollout=False, marker=True)
        self.reconcile(worker)
        thread = self.fake.threads[worker["id"]]
        original = thread["turns"][0]
        original["status"] = "interrupted"
        self.manager.on_event({"method": "turn/completed", "params": {"threadId": worker["id"], "turn": original}})
        self.reconcile(worker)
        self.assertEqual(self.manager.store.worker(worker["id"])["active_turn"], recovery["id"])
        view = self.manager.sync(worker["id"], worker["router"])
        self.assertEqual(view["sync_token"], baseline)
        self.assertEqual(view["external_turn_ids"], [])
        self.assertEqual(view["recent_turns"][0]["messages"][0]["source"], "daemon_recovery")
        recovery["items"].append({"type": "userMessage", "content": [{"type": "text", "text": "Human correction"}]})
        human_view = self.manager.sync(worker["id"], worker["router"])
        self.assertNotEqual(human_view["sync_token"], baseline)
        self.assertEqual(human_view["recent_turns"][0]["messages"][-1]["source"], "external_or_unknown")
        self.assertEqual(self.events("result"), [])
        self.fake.complete(worker["id"], "Continued output")
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"])["state"], "READY")
        self.assertEqual(self.events("external_turn"), [])

    def test_start_notice_before_rollout_flush_does_not_finalize_root(self):
        worker, task = self.task()
        thread = self.fake.threads[worker["id"]]
        recovery = self.recover_turn(worker, task["turn"])
        path = Path(thread["path"])
        attribution = path.read_bytes()
        path.write_bytes(b"")
        thread["turns"].pop()
        thread["turns"][0]["status"] = "interrupted"
        self.manager.on_event({"method": "turn/started", "params": {"threadId": worker["id"], "turn": recovery}})
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"])["state"], "RUNNING")
        self.assertEqual(self.manager.store.worker(worker["id"])["active_turn"], recovery["id"])
        self.assertEqual(self.events("external_turn"), [])
        path.write_bytes(attribution)
        thread["turns"].append(recovery)
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"])["turn"], recovery["id"])
        self.assertEqual(self.events("result"), [])

    def test_multiple_recoveries_keep_original_task_binding(self):
        worker, task = self.task()
        first = self.recover_turn(worker, task["turn"])
        self.reconcile(worker)
        first["status"] = "interrupted"
        second = self.recover_turn(worker, task["turn"])
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"])["turn"], second["id"])
        self.assertEqual(self.events("native_recovery_turn")[-1]["old_turn"], first["id"])
        self.assertEqual(self.manager.sync(worker["id"], worker["router"])["external_turn_ids"], [])

    def test_recovery_without_task_is_reported_without_changing_mode(self):
        worker = self.opened()["worker"]
        turn = self.recover_turn(worker, "unregistered-turn")
        self.reconcile(worker)
        self.assertEqual(self.manager.store.worker(worker["id"])["mode"], "automatic")
        self.assertEqual(self.manager.sync(worker["id"], worker["router"])["external_turn_ids"], [])
        self.assertEqual(self.events("native_recovery_turn")[0]["new_turn"], turn["id"])
        self.assertEqual(self.events("external_turn"), [])

    def test_router_cancel_is_preserved_and_reported(self):
        worker, task = self.task()
        cancelled = self.manager.cancel(task["id"], worker["router"])
        self.recover_turn(worker, task["turn"])
        self.reconcile(worker)
        self.assertEqual(self.manager.store.task(task["id"]), cancelled)
        self.assertEqual(self.events("native_recovery_turn")[0]["disposition"], "router_cancelled")
        self.assertEqual(self.events("external_turn"), [])
        with self.assertRaises(ValueError):
            self.manager.review(task["id"], worker["router"], True, "Explicit Router stop")

    def test_human_linked_turn_still_changes_mode(self):
        worker, task = self.task()
        self.recover_turn(worker, task["turn"], trigger="user")
        self.reconcile(worker)
        self.assertEqual(self.manager.store.worker(worker["id"])["mode"], "external")
        self.assertEqual(len(self.events("external_turn")), 1)
        self.assertEqual(self.events("native_recovery_turn"), [])

    def test_native_cancellation_with_stored_output_can_be_accepted(self):
        worker, task = self.task()
        self.fake.complete(worker["id"], "Output before interruption")
        self.fake.threads[worker["id"]]["turns"][-1]["status"] = "interrupted"
        self.reconcile(worker)
        report = self.manager.review(task["id"], worker["router"], True, "Checked stored output")
        self.assertEqual((report["state"], report["previous_state"]), ("ACCEPTED", "CANCELLED"))
        self.assertTrue(self.events("review")[-1]["stored_result"])

    def test_recovery_of_independent_review_and_temp_is_reported_only(self):
        for options in ({"permission": "independent-review"}, {"kind": "temp"}):
            with self.subTest(options=options):
                worker, task = self.task(**options)
                turn = self.recover_turn(worker, task["turn"], rollout=False, marker=True)
                self.manager.on_event({"method": "turn/started", "params": {"threadId": worker["id"], "turn": turn}})
                self.reconcile(worker)
                self.assertEqual(self.manager.store.task(task["id"])["turn"], task["turn"])
                self.assertEqual(self.manager.store.worker(worker["id"])["mode"], worker["mode"])
                self.assertEqual(self.events("native_recovery_turn")[-1]["disposition"], "unsupported_worker")
                self.assertEqual(self.events("external_turn"), [])

    def test_review_native_cancellation_with_proof(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                worker, task = self.task()
                thread = self.fake.threads[worker["id"]]
                thread["turns"][-1]["status"] = "interrupted"
                thread["status"] = {"type": "idle"}
                self.reconcile(worker)
                self.recover_turn(worker, task["turn"])
                self.fake.complete(worker["id"], "Reviewed native work")
                with self.assertRaises(ValueError):
                    self.manager.review(task["id"], "another-router", accepted, "Verified")
                with self.assertRaises(ValueError):
                    self.manager.review(task["id"], worker["router"], accepted, " ")
                report = self.manager.review(task["id"], worker["router"], accepted, "Verified native output")
                self.assertEqual(report["state"], "ACCEPTED" if accepted else "DISMISSED")
                self.assertEqual(report["previous_state"], "CANCELLED")
                self.assertEqual(self.events("review")[-1]["previous_state"], "CANCELLED")
                self.reconcile(worker)
                self.assertEqual(self.manager.store.task(task["id"])["state"], report["state"])
