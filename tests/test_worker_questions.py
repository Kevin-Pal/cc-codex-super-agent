import json
import unittest
from unittest.mock import patch

import test_workflow


class WorkerQuestionTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_workflow.WorkflowTests.send

    def test_new_workers_disable_both_native_question_tools_by_session_config(self):
        self.manager.register_router("router-a", "Data platform", str(self.project))
        for index, options in enumerate(({}, {"kind": "temp"}, {"permission": "independent-review"})):
            with self.subTest(options=options), patch.object(self.fake, "request", wraps=self.fake.request) as request:
                with patch("shutil.which", return_value=None):
                    self.manager.open("router-a", "Data platform", str(self.project), "Exports", stream=str(index), **options)
                params = next(call.args[1] for call in request.call_args_list if call.args[0] == "thread/start")
                self.assertIs(params["config"].get("tools.experimental_request_user_input.enabled"), False)
                self.assertEqual(params["approvalPolicy"], "never")
                expected = "read-only" if options.get("permission") == "independent-review" else "danger-full-access"
                self.assertEqual(params["sandbox"], expected)

    def test_same_id_repair_passes_the_question_policy_to_native_resume(self):
        opened = self.opened()
        with patch.object(self.fake, "request", wraps=self.fake.request) as request:
            self.manager.repair(opened["worker"]["id"], "router-a", "Restore approved project entry")
        params = next(call.args[1] for call in request.call_args_list if call.args[0] == "thread/resume")
        self.assertIs(params["config"].get("tools.experimental_request_user_input.enabled"), False)

    def test_recovery_passes_question_config_only_for_automatic_router_created_workers(self):
        tid = self.opened()["worker"]["id"]
        for origin, mode in (("worker", "automatic"), ("worker", "manual"), ("worker", "paused"), ("user-selected", "automatic")):
            with self.subTest(origin=origin, mode=mode):
                self.manager.store.execute("UPDATE workers SET origin=?,mode=? WHERE id=?", (origin, mode, tid))
                with patch.object(self.fake, "request", wraps=self.fake.request) as request:
                    self.manager.recover()
                params = next(call.args[1] for call in request.call_args_list if call.args[0] == "thread/resume")
                if origin == "worker" and mode == "automatic":
                    self.assertIs(params["config"].get("tools.experimental_request_user_input.enabled"), False)
                else:
                    self.assertNotIn("config", params)

    def test_dispatch_to_reused_worker_includes_noninteractive_blocked_contract(self):
        opened = self.opened()
        reused = self.opened()
        self.assertEqual(reused["worker"]["id"], opened["worker"]["id"])
        task = self.send(reused)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(task["task_id"])))
        text = self.fake.started[-1][1]["input"][0]["text"]
        self.assertIn("Do not use interactive user-input tools", text)
        self.assertIn("Router cannot see", text)
        self.assertIn("conservative nonblocking choices", text)
        self.assertIn("report assumptions", text)
        self.assertIn("return BLOCKED with concrete questions", text)
        self.assertEqual(len(self.fake.threads), 1)

    def test_native_question_request_is_rejected_without_waiting_or_fabricated_answers(self):
        opened = self.opened()
        task = self.send(opened)
        self.manager._dispatch(self.manager.store.task(task["task_id"]))
        for request_id in (0, "question-1"):
            with self.subTest(request_id=request_id), patch.object(self.fake, "_send_frame", create=True) as send_frame:
                self.manager.on_event({"id": request_id, "method": "item/tool/requestUserInput", "params": {
                    "threadId": opened["worker"]["id"], "turnId": "turn-0", "itemId": "question",
                    "isBlocking": True, "questions": [{"id": "choice", "question": "Which input?"}],
                }})
                send_frame.assert_called_once()
                response = json.loads(send_frame.call_args.args[0])
                self.assertEqual(response["id"], request_id)
                self.assertEqual(response["error"]["code"], -32601)
                self.assertNotIn("result", response)
        self.assertEqual(self.manager.store.task(task["task_id"])["state"], "RUNNING")
        events = self.manager.store.rows("SELECT payload FROM events WHERE kind='unsupported_request'")
        self.assertEqual(len(events), 2)
        self.assertTrue(all(json.loads(event["payload"])["method"] == "item/tool/requestUserInput" for event in events))

    def test_status_preserves_native_waiting_on_user_input_flag(self):
        opened = self.opened()
        tid = opened["worker"]["id"]
        self.fake.threads[tid]["status"] = {"type": "active", "activeFlags": ["waitingOnUserInput"]}
        self.assertEqual(self.manager.status(tid, "router-a")["status"],
                         {"type": "active", "activeFlags": ["waitingOnUserInput"]})
