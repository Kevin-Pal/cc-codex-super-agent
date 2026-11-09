import unittest
import test_workflow
from claude_codex_workflow.conversations import visible


class HumanSteeringSyncTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_workflow.WorkflowTests.send

    def started(self):
        opened = self.opened()
        task = self.send(opened)
        self.manager._dispatch(self.manager.store.task(task['task_id']))
        tid = opened['worker']['id']
        native = self.fake.threads[tid]['turns'][-1]
        original = self.fake.started[-1][1]['input'][0]['text']
        native['items'] = [{'type':'userMessage','content':[{'type':'text','text':original}]}]
        return opened, native

    def test_human_steering_inside_managed_turn_invalidates_sync(self):
        opened, native = self.started()
        tid = opened['worker']['id']
        before = self.manager.sync(tid, 'router-a')['sync_token']
        native['items'].append({'type':'userMessage','content':[{'type':'text','text':'Human correction: preserve the original data.'}]})
        after = self.manager.sync(tid, 'router-a')['sync_token']
        self.assertNotEqual(before, after)

    def queued_after(self, opened):
        tid = opened['worker']['id']
        view = self.manager.sync(tid, 'router-a')
        return self.manager.send(tid, 'router-a', 'Old queued followup', 'authorized task', view['sync_token'])

    def finish_native(self, opened, native):
        native['status'] = 'completed'
        native['items'].append({'type':'agentMessage','phase':'final_answer','text':'finished'})
        self.fake.threads[opened['worker']['id']]['status'] = {'type':'idle'}
        self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))

    def test_queued_followup_blocks_after_human_correction_inside_own_turn(self):
        opened, native = self.started()
        queued = self.queued_after(opened)
        native['items'].append({'type':'userMessage','content':[{'type':'text','text':'Human changed the permitted output.'}]})
        self.finish_native(opened, native)
        self.assertFalse(self.manager._dispatch(self.manager.store.task(queued['task_id'])))
        self.assertEqual(self.manager.store.task(queued['task_id'])['state'], 'BLOCKED')
        self.assertEqual(len(self.fake.started), 1)

    def test_own_original_input_and_final_do_not_invalidate_normal_followup(self):
        opened = self.opened()
        first = self.send(opened)
        queued = self.queued_after(opened)
        self.manager._dispatch(self.manager.store.task(first['task_id']))
        native = self.fake.threads[opened['worker']['id']]['turns'][-1]
        text = self.fake.started[-1][1]['input'][0]['text']
        native['items'] = [{'type':'userMessage','content':[{'type':'text','text':text}]}]
        self.finish_native(opened, native)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(queued['task_id'])))
        self.assertEqual(self.manager.store.task(queued['task_id'])['state'], 'RUNNING')

    def test_merged_attachment_input_is_checked_conservatively(self):
        opened, native = self.started()
        tid = opened['worker']['id']
        before = self.manager.sync(tid, 'router-a')['sync_token']
        native['items'][0]['content'].append({'type':'image','url':'synthetic-image-reference'})
        after = self.manager.sync(tid, 'router-a')['sync_token']
        self.assertNotEqual(before, after)

    def test_legacy_turns_without_digest_keep_the_previous_ownership_rule(self):
        # Pre-0.4 tasks have no recorded input. Counting their turns as changed
        # would move the token whenever an old turn leaves the 20-turn window.
        opened, native = self.started()
        tid = opened['worker']['id']
        self.manager.store.execute('UPDATE tasks SET input_digest=NULL WHERE worker=?',(tid,))
        before = self.manager.sync(tid, 'router-a')['sync_token']
        native['items'][0]['content'][0]['text'] += '\nMerged text in a pre-upgrade turn'
        self.assertEqual(before, self.manager.sync(tid, 'router-a')['sync_token'])

    def complete_turn(self, tid):
        turn = self.fake.threads[tid]['turns'][-1]
        text = self.fake.started[-1][1]['input'][0]['text']
        turn.update(status='completed', items=[{'type':'userMessage','content':[{'type':'text','text':text}]},
                                               {'type':'agentMessage','phase':'final_answer','text':'done'}])
        self.fake.threads[tid]['status'] = {'type':'idle'}
        self.manager.reconcile(self.manager.store.worker(tid))

    def test_queued_followup_survives_legacy_turn_leaving_window_after_upgrade(self):
        opened = self.opened()
        tid = opened['worker']['id']
        for index in range(20):
            token = self.manager.sync(tid, 'router-a')['sync_token']
            task = self.manager.send(tid, 'router-a', 'legacy task %d' % index, 'authorized task', token)
            self.manager._dispatch(self.manager.store.task(task['task_id']))
            self.complete_turn(tid)
        self.manager.store.execute('UPDATE tasks SET input_digest=NULL WHERE worker=?', (tid,))
        token = self.manager.sync(tid, 'router-a')['sync_token']
        first = self.manager.send(tid, 'router-a', 'first after upgrade', 'authorized task', token)
        second = self.manager.send(tid, 'router-a', 'second after upgrade', 'authorized task', token)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(first['task_id'])))
        self.complete_turn(tid)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(second['task_id'])))
        self.assertEqual(self.manager.store.task(second['task_id'])['state'], 'RUNNING')

    def test_router_steer_is_not_mistaken_for_human_correction(self):
        opened, native = self.started()
        tid = opened['worker']['id']
        queued = self.queued_after(opened)
        self.manager.steer(tid, 'router-a', native['id'], 'Keep the existing field order.', 'user approved correction')
        managed = self.manager.store.one('SELECT id,input_digest FROM tasks WHERE turn=?', (native['id'],))
        from claude_codex_workflow.conversations import managed_inputs
        sources = [r['source'] for r in visible(native, managed_inputs(self.manager.store, tid)[native['id']])]
        self.assertEqual(sources, ['router_task', 'router_steer'])
        self.finish_native(opened, native)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(queued['task_id'])))

    def test_human_input_after_router_steer_still_invalidates(self):
        opened, native = self.started()
        tid = opened['worker']['id']
        self.manager.steer(tid, 'router-a', native['id'], 'Keep the existing field order.', 'user approved correction')
        before = self.manager.sync(tid, 'router-a')['sync_token']
        native['items'].append({'type':'userMessage','content':[{'type':'text','text':'Human: also drop column B.'}]})
        self.assertNotEqual(before, self.manager.sync(tid, 'router-a')['sync_token'])

    def test_extra_copy_of_router_steer_is_external_and_blocks_old_queue(self):
        from copy import deepcopy
        from claude_codex_workflow.conversations import managed_inputs
        opened, native = self.started()
        tid = opened['worker']['id']
        self.manager.steer(tid, 'router-a', native['id'], 'Keep the field order.', 'approved correction')
        queued = self.queued_after(opened)
        native['items'].append(deepcopy(native['items'][-1]))
        sources = [r['source'] for r in visible(native, managed_inputs(self.manager.store, tid)[native['id']])]
        self.assertEqual(sources, ['router_task', 'router_steer', 'external_or_unknown'])
        self.finish_native(opened, native)
        self.assertFalse(self.manager._dispatch(self.manager.store.task(queued['task_id'])))
        self.assertEqual(self.manager.store.task(queued['task_id'])['state'], 'BLOCKED')

    def test_two_identical_authorized_steers_remain_router_inputs(self):
        from claude_codex_workflow.conversations import managed_inputs
        opened, native = self.started()
        tid = opened['worker']['id']
        queued = self.queued_after(opened)
        for _ in range(2):
            self.manager.steer(tid, 'router-a', native['id'], 'Keep the field order.', 'approved correction')
        sources = [r['source'] for r in visible(native, managed_inputs(self.manager.store, tid)[native['id']])]
        self.assertEqual(sources, ['router_task', 'router_steer', 'router_steer'])
        self.finish_native(opened, native)
        self.assertTrue(self.manager._dispatch(self.manager.store.task(queued['task_id'])))

    def test_merged_human_input_cannot_borrow_router_provenance(self):
        opened, native = self.started()
        managed = self.manager.store.one('SELECT id,input_digest FROM tasks WHERE worker=?', (opened['worker']['id'],))
        self.assertEqual(visible(native, managed)[0]['source'], 'router_task')
        native['items'][0]['content'][0]['text'] += '\nHuman changed the scope.'
        self.assertEqual(visible(native, managed)[0]['source'], 'external_or_unknown')

    def test_repeated_identical_input_is_not_a_second_router_original(self):
        opened, native = self.started()
        tid = opened['worker']['id']
        before = self.manager.sync(tid, 'router-a')['sync_token']
        native['items'].append({'type':'userMessage','content':list(native['items'][0]['content'])})
        self.assertNotEqual(before, self.manager.sync(tid, 'router-a')['sync_token'])
        managed = self.manager.store.one('SELECT id,input_digest FROM tasks WHERE worker=?', (tid,))
        self.assertEqual(visible(native, managed)[1]['source'], 'external_or_unknown')
