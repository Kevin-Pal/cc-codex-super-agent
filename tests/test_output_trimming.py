import contextlib
import copy
import io
import unittest
from unittest.mock import patch

import test_workflow
from claude_codex_workflow.cli import main
from claude_codex_workflow.conversations import Conversations, managed_inputs, visible
from claude_codex_workflow.service import dispatch


class OutputTrimmingTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened

    def started(self):
        opened = self.opened()
        tid = opened["worker"]["id"]
        prompt = "Router task: " + "任" * 3000 + "ORIGINAL_PROMPT_SUFFIX"
        task = self.manager.send(tid, "router-a", prompt, "approved outcome", opened["sync"]["sync_token"])
        self.manager._dispatch(self.manager.store.task(task["task_id"]))
        text = self.fake.started[-1][1]["input"][0]["text"]
        native = self.fake.threads[tid]["turns"][-1]
        native["items"] = [{"id": "original", "type": "userMessage", "content": [{"type": "text", "text": text}]}]
        return task["task_id"], tid, native, text

    def conversation(self):
        task, tid, native, original = self.started()
        self.manager.steer(tid, "router-a", native["id"], "Router steer: " + "s" * 800, "approved correction")
        native["items"].extend([
            {"id": "human", "type": "userMessage", "content": [{"type": "text", "text": "Human: " + "h" * 600}]},
            {"id": "answer", "type": "agentMessage", "phase": "final_answer", "text": "Worker: " + "w" * 700},
        ])
        return task, tid, native, original

    def test_result_and_inbox_only_include_prompt_when_requested(self):
        task, tid, native, original = self.started()
        self.manager.store.finish(task, "READY", result="Worker result")
        for operation in ("result", "inbox"):
            params = {"router": "router-a", **({"task_id": task} if operation == "result" else {})}
            with self.subTest(operation=operation):
                result = dispatch(self.manager, {"operation": operation, "params": params})
                row = result[0] if operation == "inbox" else result
                self.assertNotIn("prompt", row)
                self.assertEqual(row["result"], "Worker result")
                result = dispatch(self.manager, {"operation": operation, "params": {**params, "with_prompt": True}})
                row = result[0] if operation == "inbox" else result
                self.assertEqual(row["prompt"], self.manager.store.task(task)["prompt"])
        self.assertIn("ORIGINAL_PROMPT_SUFFIX", self.manager.store.task(task)["prompt"])

    def test_cli_with_prompt_option_reaches_result_and_inbox(self):
        for command in ("result", "inbox"):
            for requested in (False, True):
                with self.subTest(command=command, requested=requested):
                    args = [command, *(["task"] if command == "result" else []), "--router", "router-a"]
                    if requested:
                        args.append("--with-prompt")
                    with patch("claude_codex_workflow.cli.call", return_value={"state": "READY"}) as call, contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(args), 0)
                    self.assertIs(call.call_args.args[1]["with_prompt"], requested)

    def test_review_is_compact_without_changing_evidence_or_decision(self):
        task, tid, native, original = self.started()
        self.manager.store.finish(task, "READY", result="Worker evidence: " + "e" * 3000)
        result = self.manager.review(task, "router-a", True, "L2: inspected artifact and tests")
        self.assertEqual(result["id"], task)
        self.assertEqual(result["state"], "ACCEPTED")
        self.assertEqual(result["verdict"], "accept")
        self.assertEqual(result["note"], "L2: inspected artifact and tests")
        self.assertNotIn("prompt", result)
        self.assertNotIn("result", result)
        stored = self.manager.store.task(task)
        self.assertIn("ORIGINAL_PROMPT_SUFFIX", stored["prompt"])
        self.assertEqual(stored["result"], "Worker evidence: " + "e" * 3000)

    def test_sync_trims_only_router_inputs_without_changing_tokens_or_fingerprints(self):
        task, tid, native, original = self.conversation()
        result = self.manager.sync(tid, "router-a")
        messages = result["recent_turns"][0]["messages"]
        self.assertEqual([m["source"] for m in messages], ["router_task", "router_steer", "external_or_unknown", "worker"])
        for message, text in zip(messages[:2], [original, native["items"][1]["content"][0]["text"]]):
            self.assertTrue(message["text"].startswith(text[:200]))
            self.assertIn("…", message["text"])
            self.assertEqual(message["total_chars"], len(text))
            self.assertLess(len(message["text"]), 250)
        self.assertEqual(messages[2]["text"], native["items"][2]["content"][0]["text"])
        self.assertEqual(messages[3]["text"], native["items"][3]["text"])
        with patch("claude_codex_workflow.conversations.router_preview", side_effect=lambda text: text):
            untrimmed = self.manager.sync(tid, "router-a")
        self.assertEqual(result["sync_token"], untrimmed["sync_token"])
        self.assertEqual(result["_fingerprints"], untrimmed["_fingerprints"])
        native["items"][2]["content"][0]["text"] += " Changed human scope."
        self.assertNotEqual(result["sync_token"], self.manager.sync(tid, "router-a")["sync_token"])

    def test_history_router_previews_are_excluded_from_unread_and_receipts(self):
        task, tid, native, original = self.conversation()
        records = visible(native, managed_inputs(self.manager.store, tid)[native["id"]])
        self.assertEqual(records[0]["text"], original)
        # An older release may already have observed this input as unread.
        row = records[0]
        self.manager.store.execute("INSERT INTO interaction_reads VALUES(?,?,?,?,?,0)",
                                   ("router-a", tid, row["key"], row["fingerprint"], len(original)))
        history = self.manager.history(tid, "router-a")
        self.assertTrue(history["messages"][0]["preview"])
        self.assertFalse(history["messages"][0]["unread_tracked"])
        self.assertEqual(history["messages"][0]["total_chars"], len(original))
        self.assertLess(len(history["messages"][0]["text"]), 250)
        receipt = Conversations(self.manager).load(history["view_token"], "router-a", tid, "receipt")
        self.assertEqual({r["key"] for r in receipt}, {r["key"] for r in records[2:]})
        self.assertIsNone(self.manager.store.one("SELECT * FROM interaction_reads WHERE item=?", (row["key"],)))
        unread = self.manager.unread(tid, "router-a")
        self.assertEqual([r["source"] for r in unread["messages"]], ["external_or_unknown", "worker"])
        self.assertEqual(unread["read_state"]["observed_unread_messages"], 2)
        self.manager.unread(tid, "router-a", ack=history["view_token"])
        self.assertEqual(self.manager.unread(tid, "router-a")["read_state"]["state"], "synced")

    def test_duplicate_router_text_remains_full_external_input(self):
        task, tid, native, original = self.started()
        duplicate = copy.deepcopy(native["items"][0]); duplicate["id"] = "human-copy"
        native["items"].append(duplicate)
        history = self.manager.history(tid, "router-a")
        self.assertEqual(history["messages"][1]["source"], "external_or_unknown")
        self.assertEqual(history["messages"][1]["text"], original)
        unread = self.manager.unread(tid, "router-a")
        self.assertEqual(len(unread["messages"]), 1)
        self.assertEqual(unread["messages"][0]["text"], original)

    def test_partial_external_delivery_never_acknowledges_hidden_suffix(self):
        task, tid, native, original = self.conversation()
        page = self.manager.unread(tid, "router-a", max_chars=256)
        self.assertEqual(page["messages"][0]["source"], "external_or_unknown")
        self.assertEqual(page["messages"][0]["offset"], 0)
        self.assertEqual(len(page["messages"][0]["text"]), 256)
        self.manager.unread(tid, "router-a", ack=page["view_token"])
        row = self.manager.store.one("SELECT read_chars,total FROM interaction_reads WHERE read_chars>0")
        self.assertEqual(row["read_chars"], 256)
        self.assertGreater(row["total"], row["read_chars"])
        self.assertEqual(self.manager.unread(tid, "router-a")["read_state"]["state"], "unread")

    def test_history_preview_pagination_keeps_external_receipts_at_original_offsets(self):
        task, tid, native, original = self.conversation()
        page = self.manager.history(tid, "router-a", max_chars=256)
        self.assertIsNone(page["view_token"])
        self.assertTrue(page["next_cursor"])
        texts = {"external_or_unknown": "", "worker": ""}
        for _ in range(15):
            self.assertLessEqual(sum(len(m["text"]) for m in page["messages"]), 256)
            for message in page["messages"]:
                if message["source"] in texts:
                    self.assertEqual(message["offset"], len(texts[message["source"]]))
                    texts[message["source"]] += message["text"]
            if page["view_token"]:
                self.manager.unread(tid, "router-a", ack=page["view_token"])
            if not page["next_cursor"]:
                break
            page = self.manager.history(tid, "router-a", max_chars=256, cursor=page["next_cursor"])
        self.assertEqual(texts["external_or_unknown"], native["items"][2]["content"][0]["text"])
        self.assertEqual(texts["worker"], native["items"][3]["text"])
        self.assertEqual(self.manager.unread(tid, "router-a")["read_state"]["state"], "synced")
