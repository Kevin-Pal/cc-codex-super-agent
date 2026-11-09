import copy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from claude_codex_workflow.cli import main, parser
from unittest.mock import patch
from claude_codex_workflow.conversations import Conversations, visible
from claude_codex_workflow.manager import Manager
from claude_codex_workflow.service import dispatch
from test_workflow import FakeNative


def turn(number, text=None):
    return {"id": "t" + str(number), "status": "completed", "items": [
        {"type": "userMessage", "id": "u" + str(number), "content": [{"type": "text", "text": "human " + str(number)}]},
        {"type": "agentMessage", "id": "c" + str(number), "phase": "commentary", "text": "visible progress"},
        {"type": "reasoning", "id": "r" + str(number), "summary": ["Public summary"], "content": ["RAW_PRIVATE_REASONING"]},
        {"type": "commandExecution", "id": "tool", "command": "python -m unittest", "status": "completed", "exitCode": 0, "aggregatedOutput": "RAW_TOOL_LOG"},
        {"type": "agentMessage", "id": "a" + str(number), "phase": "final_answer", "text": text or "final " + str(number)}]}


class PagedNative(FakeNative):
    def __init__(self):
        super().__init__()
        self.calls = []

    def request(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "thread/turns/list":
            turns = list(reversed(self.threads[params["threadId"]]["turns"]))
            start, size = int(params.get("cursor", 0)), params.get("limit", 5)
            return {"data": copy.deepcopy(turns[start:start+size]), "nextCursor": str(start+size) if start+size < len(turns) else None}
        return super().request(method, params)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.native = PagedNative()
        self.m = Manager(self.root/'state', client=self.native)
        self.m.register_router('router-a', 'A', str(self.root))
        self.m.register_router('router-b', 'B', str(self.root))
        self.tid = 'personal-1'
        self.native.threads[self.tid] = {'id':self.tid, 'cwd':str(self.root), 'name':'personal',
                                         'ephemeral':False, 'status':{'type':'idle'}, 'turns':[turn(1),turn(2)]}

    def tearDown(self):
        self.m.close()
        self.temp.cleanup()

    def history(self, **kwargs):
        return self.m.history(self.tid, 'router-a', **kwargs)

    def unread(self, **kwargs):
        return self.m.unread(self.tid, 'router-a', **kwargs)

    def ack(self, page):
        return self.unread(ack=page['view_token'])

    def test_history_keeps_user_and_final_not_reasoning_or_commentary(self):
        data = self.history()
        texts = [x['text'] for x in data['messages']]
        self.assertEqual(texts, ['human 2','final 2','human 1','final 1'])
        self.assertNotIn('RAW_PRIVATE_REASONING', json.dumps(data))
        self.assertNotIn('visible progress', json.dumps(data))
        self.assertFalse(self.m.store.one('SELECT id FROM workers WHERE id=?',(self.tid,)))
        self.assertTrue(all(m in {'thread/read','thread/turns/list'} for m,p in self.native.calls))

    def test_explicit_public_summary_and_tools_only(self):
        data = self.m.status(self.tid,'router-a',details=True)
        text = json.dumps(data)
        self.assertIn('Public summary',text)
        self.assertIn('python -m unittest',text)
        self.assertNotIn('RAW_PRIVATE_REASONING',text)
        self.assertNotIn('RAW_TOOL_LOG',text)
        self.assertEqual(data['last_result']['text'],'final 2')

    def test_history_reads_do_not_ack(self):
        page = self.history()
        self.assertEqual(self.unread()['read_state']['observed_unread_messages'],4)
        self.ack(page)
        self.assertEqual(self.unread()['read_state']['state'],'synced')
        self.assertEqual(self.unread()['messages'],[])

    def test_new_human_input_after_ack_reappears(self):
        self.ack(self.history())
        self.native.threads[self.tid]['turns'].append(turn(3))
        result = self.unread()
        self.assertEqual([m['text'] for m in result['messages']],['human 3','final 3'])
        self.assertEqual(result['messages'][0]['source'],'external_or_unknown')

    def test_changed_existing_message_invalidates_old_receipt(self):
        page = self.history()
        self.native.threads[self.tid]['turns'][-1]['items'][0]['content'][0]['text']='new human correction'
        self.unread()
        with self.assertRaisesRegex(ValueError,'changed'):
            self.ack(page)
        self.assertEqual(self.unread()['read_state']['observed_unread_messages'],4)

    def test_read_receipts_scoped_to_router_and_thread(self):
        page = self.history()
        with self.assertRaisesRegex(ValueError,'scoped'):
            self.m.unread(self.tid,'router-b',ack=page['view_token'])
        self.ack(page)
        self.assertEqual(self.m.unread(self.tid,'router-b')['read_state']['observed_unread_messages'],4)

    def test_more_than_twenty_turns_are_reachable(self):
        self.native.threads[self.tid]['turns']=[turn(i) for i in range(27)]
        page = self.unread(turns=5)
        found=[]
        for _ in range(10):
            found.extend(m['text'] for m in page['messages'])
            self.ack(page)
            if not page['next_cursor']:
                break
            page=self.unread(turns=5,cursor=page['next_cursor'])
        self.assertEqual(len(found),54)
        self.assertIn('human 0',found)
        self.assertEqual(self.unread()['read_state']['state'],'synced')

    def test_partial_scan_cannot_report_synced(self):
        self.native.threads[self.tid]['turns']=[turn(i) for i in range(9)]
        self.ack(self.history(turns=1))
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'unknown')

    def test_long_message_fragments_not_silently_read(self):
        self.native.threads[self.tid]['turns']=[turn(1,'x'*900)]
        page=self.unread(max_chars=256)
        self.assertTrue(page['next_cursor'])
        self.ack(page)
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'unread')
        text=''.join(x['text'] for x in page['messages'] if x['role']=='agent')
        for _ in range(10):
            if not page['next_cursor']: break
            page=self.unread(max_chars=256,cursor=page['next_cursor'])
            text+=''.join(x['text'] for x in page['messages'] if x['role']=='agent')
            self.ack(page)
        self.assertEqual(text,'x'*900)
        self.assertEqual(self.unread()['read_state']['state'],'synced')

    def test_out_of_order_fragment_ack_is_atomic(self):
        self.native.threads[self.tid]['turns']=[turn(1,'x'*900)]
        first=self.unread(max_chars=256)
        second=self.unread(max_chars=256,cursor=first['next_cursor'])
        with self.assertRaisesRegex(ValueError,'Earlier'):
            self.ack(second)
        self.assertEqual(self.unread()['messages'][0]['text'],'human 1')

    def test_page_changed_during_fragment_read_fails_without_ack(self):
        page=self.history(max_chars=256)
        self.native.threads[self.tid]['turns'][-1]['items'][-1]['text']='y'*900
        page=self.history(max_chars=256)
        self.native.threads[self.tid]['turns'].append(turn(3))
        with self.assertRaisesRegex(ValueError,'page changed'):
            self.history(max_chars=256,cursor=page['next_cursor'])

    def test_roster_read_state_cached_and_external_event_invalidates(self):
        self.m.store.register(self.tid,'worker','router-a','worker',str(self.root),project_root=str(self.root))
        self.assertEqual(self.m.store.roster('router-a')[0]['unread']['state'],'unknown')
        self.ack(self.history())
        self.assertEqual(self.m.store.roster('router-a')[0]['unread']['state'],'synced')
        self.m.store.event('external_turn',worker=self.tid,payload={'turn_id':'later'})
        self.assertTrue(self.m.store.roster('router-a')[0]['unread']['needs_refresh'])
        self.assertEqual(self.m.store.roster('router-a')[0]['unread']['state'],'unknown')

    def test_source_attribution_does_not_assume_all_native_user_messages_are_human(self):
        t=turn(1)
        t['items'][0]['content'][0]['text']='[CCW task task-1]\nDo this'
        self.assertEqual(visible(t,{'id':'task-1'})[0]['source'],'managed_turn_input')
        self.assertEqual(visible(t)[0]['source'],'external_or_unknown')

    def test_status_never_marks_messages_read(self):
        result=self.m.status(self.tid,'router-a')
        self.assertEqual(result['read_state']['observed_unread_messages'],4)
        self.assertEqual(len(self.unread()['messages']),4)

    def test_ephemeral_history_is_explicitly_unavailable(self):
        self.native.threads[self.tid]['ephemeral']=True
        self.assertFalse(self.m.status(self.tid,'router-a')['history_available'])
        with self.assertRaisesRegex(ValueError,'Ephemeral'):
            self.history()

    def test_cursor_mode_change_and_unregistered_reader_are_rejected(self):
        page=self.history(turns=1)
        with self.assertRaisesRegex(ValueError,'same history mode'):
            self.unread(turns=1,cursor=page['next_cursor'])
        with self.assertRaisesRegex(ValueError,'Register'):
            self.m.status(self.tid,'unregistered')

    def test_read_marks_survive_restart_without_copying_transcript(self):
        self.ack(self.history())
        self.m.close()
        self.m=Manager(self.root/'state',client=self.native)
        self.assertEqual(self.unread()['read_state']['state'],'synced')
        raw=''.join(r['payload'] for r in self.m.store.rows('SELECT payload FROM interaction_tokens'))
        self.assertNotIn('human 1',raw)
        self.assertNotIn('RAW_PRIVATE_REASONING',raw)

    def test_cli_and_structured_dispatch(self):
        args=parser().parse_args(['history',self.tid,'--turns','2','--details','--router','router-a'])
        self.assertEqual(args.turns,2)
        result=dispatch(self.m,{'operation':'status','params':{'thread_id':self.tid,'router':'router-a'}})
        self.assertFalse(result['control_changed'])

    def test_many_new_human_turns_cannot_hide_an_unscanned_gap(self):
        self.ack(self.history())
        self.native.threads[self.tid]['turns'].extend(turn(i) for i in range(3,19))
        self.ack(self.history())
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'unknown')
        page=self.unread()
        for _ in range(10):
            if page['view_token']: self.ack(page)
            if not page['next_cursor']: break
            page=self.unread(cursor=page['next_cursor'])
        self.assertEqual(self.unread()['read_state']['state'],'synced')

    def test_steering_cannot_bypass_persistent_human_control(self):
        self.m.store.register(self.tid,'worker','router-a','worker',str(self.root),project_root=str(self.root))
        for mode in ['manual','paused']:
            self.m.store.execute('UPDATE workers SET mode=? WHERE id=?',(mode,self.tid))
            with self.assertRaisesRegex(ValueError,'human control'):
                self.m.steer(self.tid,'router-a','t2','correction','user request')
        self.assertFalse(any(m=='turn/steer' for m,p in self.native.calls))

    def test_malformed_history_response_does_not_advance_read_state(self):
        original=self.native.request
        def malformed(method,params):
            return {'data':None} if method=='thread/turns/list' else original(method,params)
        self.native.request=malformed
        with self.assertRaisesRegex(ValueError,'Unverified'):
            self.history()
        self.assertIsNone(self.m.store.one('SELECT * FROM interaction_heads'))

    def test_details_have_independent_bounded_context(self):
        items=self.native.threads[self.tid]['turns'][-1]['items']
        items.extend({'type':'reasoning','id':str(i),'summary':['s'*3000],'content':['RAW_PRIVATE_REASONING']} for i in range(20))
        data=self.m.status(self.tid,'router-a',details=True)
        self.assertLess(len(json.dumps(data['progress'])),7000)
        self.assertTrue(data['progress']['truncated'])
        self.assertNotIn('RAW_PRIVATE_REASONING',json.dumps(data))

    def test_cli_auto_receipt_only_after_output_flush(self):
        class Output(io.StringIO):
            flushed=False
            def flush(self): self.flushed=True
        output=Output()
        acknowledgments=[]
        def rpc(operation,args,**kwargs):
            if args.get('ack'):
                self.assertTrue(output.flushed)
                acknowledgments.append(args['ack'])
            return dispatch(self.m,{'operation':operation,'params':args})
        with patch('claude_codex_workflow.cli.call',side_effect=rpc),contextlib.redirect_stdout(output):
            self.assertEqual(main(['unread',self.tid,'--router','router-a']),0)
        self.assertEqual(len(acknowledgments),1)
        self.assertTrue(json.loads(output.getvalue())['ok'])
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'synced')

    def test_failed_cli_output_never_records_receipt(self):
        class BrokenOutput:
            def write(self,text): raise BrokenPipeError()
            def flush(self): pass
        calls=[]
        def rpc(operation,args,**kwargs):
            calls.append(args)
            return dispatch(self.m,{'operation':operation,'params':args})
        with patch('claude_codex_workflow.cli.call',side_effect=rpc),contextlib.redirect_stdout(BrokenOutput()):
            self.assertEqual(main(['unread',self.tid,'--router','router-a']),1)
        self.assertFalse(any(x.get('ack') for x in calls))
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'unread')

    def test_failed_automatic_receipt_retains_unread_without_another_model_step(self):
        output=io.StringIO()
        def rpc(operation,args,**kwargs):
            if args.get('ack'): raise ConnectionError('receipt transport unavailable')
            return dispatch(self.m,{'operation':operation,'params':args})
        with patch('claude_codex_workflow.cli.call',side_effect=rpc),contextlib.redirect_stdout(output):
            self.assertEqual(main(['history',self.tid,'--router','router-a']),0)
        self.assertTrue(json.loads(output.getvalue())['ok'])
        self.assertEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'unread')

    def test_unread_batches_native_pages_without_model_pagination_steps(self):
        self.native.threads[self.tid]['turns']=[turn(i) for i in range(13)]
        page=self.unread(turns=2)
        self.assertEqual(len(page['messages']),26)
        self.assertGreater(page['pages_scanned'],1)
        self.assertIsNone(page['next_cursor'])
        self.ack(page)
        self.assertEqual(self.unread()['read_state']['state'],'synced')

    def test_many_tiny_messages_cannot_flood_context_metadata(self):
        self.native.threads[self.tid]['turns']=[turn(i) for i in range(90)]
        page=self.unread()
        self.assertEqual(len(page['messages']),40)
        self.assertIsNotNone(page['next_cursor'])
        self.ack(page)
        self.assertNotEqual(Conversations(self.m).summary('router-a',self.tid)['state'],'synced')


if __name__=='__main__':
    unittest.main()
