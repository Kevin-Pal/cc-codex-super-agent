import difflib
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

import test_workflow

from claude_codex_workflow.cli import parser
from claude_codex_workflow.service import dispatch
from claude_codex_workflow.store import Store


class ParallelDispatchTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown

    def open(self, stream, router='router-a', **kwargs):
        self.manager.register_router(router, router, str(self.project))
        with patch('shutil.which', return_value=None):
            return self.manager.open(router, router, str(self.project), stream, stream=stream, **kwargs)

    def send(self, opened, prompt='Work on your assigned file', **kwargs):
        worker = opened['worker']
        return self.manager.send(worker['id'], worker['router'], prompt, 'owner authorization',
                                 opened['sync']['sync_token'], **kwargs)['task_id']

    def state(self, task):
        return self.manager.store.task(task)['state']

    def complete(self, opened):
        worker = opened['worker']['id']
        self.fake.complete(worker)
        self.manager.reconcile(self.manager.store.worker(worker))

    def test_different_formal_workers_run_in_same_tree_with_cap_of_three(self):
        tasks = [self.send(self.open(str(i))) for i in range(4)]
        self.manager._schedule_once()
        self.assertEqual([self.state(t) for t in tasks], ['RUNNING'] * 3 + ['QUEUED'])
        self.assertFalse(self.manager._dispatch(self.manager.store.task(tasks[3])))

    def test_stale_dismissed_turn_does_not_block_parallel_writer(self):
        writer = self.open('writer')
        worker_id = writer['worker']['id']
        old_task = self.send(writer)
        self.manager._schedule_once()
        store = self.manager.store
        thread = self.fake.threads[worker_id]
        stale_turn = thread['turns'].pop()
        store.finish(old_task, 'INCONCLUSIVE', error='Native connection lost')
        self.manager.review(old_task, 'router-a', False, 'Checked the interrupted work')
        dismissed = store.task(old_task)
        self.assertEqual(dismissed['state'], 'DISMISSED')

        # The dead turn was absent while idle, then reappeared when a new turn started.
        thread['status'] = {'type': 'idle'}
        writer['sync'] = self.manager.sync(worker_id, 'router-a')
        current_task = self.send(writer, prompt='New assignment')
        self.manager._schedule_once()
        self.assertEqual(self.state(current_task), 'RUNNING')
        current_turn = store.task(current_task)['turn']
        thread['turns'].insert(0, stale_turn)
        self.assertEqual([t['id'] for t in self.manager.turns(store.worker(worker_id))],
                         [current_turn, dismissed['turn']])
        self.assertTrue(all(t['status'] == 'inProgress' for t in thread['turns']))

        peer_task = self.send(self.open('peer'))
        self.assertEqual(self.state(peer_task), 'QUEUED')
        self.manager._schedule_once()
        self.assertEqual(store.worker(worker_id)['active_turn'], current_turn)
        self.assertEqual([self.state(t) for t in (current_task, peer_task)], ['RUNNING', 'RUNNING'])
        self.assertIn('commit -a', self.fake.started[-1][1]['input'][0]['text'])
        self.assertEqual(store.task(old_task), dismissed)

        self.fake.complete(worker_id)
        self.manager.on_event({'method': 'turn/completed', 'params': {
            'threadId': worker_id, 'turn': thread['turns'][-1]}})
        self.assertIsNone(store.worker(worker_id)['active_turn'])
        self.assertEqual(store.task(old_task), dismissed)

    def test_reconcile_selects_newest_unbound_turn_in_either_order(self):
        worker_id = self.open('external')['worker']['id']
        thread = self.fake.threads[worker_id]
        thread['status'] = {'type': 'active'}
        old, new = [
            {'id': f'018f0000-{step:04x}-7000-8000-000000000000', 'status': 'inProgress', 'items': []}
            for step in (1, 2)
        ]
        for order in ([old, new], [new, old]):
            with self.subTest(order=order):
                thread['turns'] = order
                self.manager.reconcile(self.manager.store.worker(worker_id))
                observed = self.manager.store.worker(worker_id)
                self.assertEqual(observed['active_turn'], new['id'])
                self.assertEqual(observed['mode'], 'external')
        self.assertEqual(len(self.manager.store.rows("SELECT 1 FROM events WHERE kind='external_turn'")), 2)

    def test_reconcile_prefers_running_or_dispatching_turn_over_newer_external_turn(self):
        writer = self.open('writer')
        worker_id = writer['worker']['id']
        task = self.send(writer)
        self.manager._schedule_once()
        store = self.manager.store
        owned = store.task(task)['turn']
        thread = self.fake.threads[worker_id]
        newer = {'id': 'turn-1', 'status': 'inProgress', 'items': []}
        thread['turns'].append(newer)
        for state in ('RUNNING', 'DISPATCHING'):
            with self.subTest(state=state):
                store.execute("UPDATE tasks SET state=? WHERE id=?", (state, task))
                self.manager.reconcile(store.worker(worker_id))
                self.assertEqual(store.worker(worker_id)['active_turn'], owned)
        self.assertEqual(store.worker(worker_id)['mode'], 'external')

    def test_reconcile_keeps_single_turn_and_active_thread_fallback(self):
        worker_id = self.open('single')['worker']['id']
        thread = self.fake.threads[worker_id]
        thread['status'] = {'type': 'active'}
        thread['turns'] = [{'id': 'one-turn', 'status': 'inProgress', 'items': []}]
        store = self.manager.store
        self.manager.reconcile(store.worker(worker_id))
        self.assertEqual(store.worker(worker_id)['active_turn'], 'one-turn')
        thread['turns'] = []
        self.manager.reconcile(store.worker(worker_id))
        self.assertEqual(store.worker(worker_id)['active_turn'], 'one-turn')
        store.execute("UPDATE workers SET active_turn=NULL WHERE id=?", (worker_id,))
        self.manager.reconcile(store.worker(worker_id))
        self.assertEqual(store.worker(worker_id)['active_turn'], 'unknown')

    def test_parallel_prompt_only_on_dispatch_with_other_writers(self):
        self.send(self.open('first'))
        self.send(self.open('second'))
        self.manager._schedule_once()
        first, second = [params['input'][0]['text'] for _, params in self.fake.started]
        self.assertNotIn('commit -a', first)
        self.assertIn('commit -a', second)

    def test_exclusive_waits_for_writer_and_blocks_later_writers(self):
        first = self.open('first')
        self.send(first)
        self.manager._schedule_once()
        exclusive = self.open('integration', exclusive=True)
        second = self.send(exclusive)
        self.manager._schedule_once()
        self.assertEqual(self.state(second), 'QUEUED')
        self.complete(first)
        self.manager._schedule_once()
        self.assertEqual(self.state(second), 'RUNNING')
        third = self.send(self.open('third'))
        self.manager._schedule_once()
        self.assertEqual(self.state(third), 'QUEUED')
        status = self.manager.status(exclusive['worker']['id'], 'router-a')
        self.assertTrue(status['task']['exclusive'])
        result = dispatch(self.manager, {'operation': 'result', 'params': {'router': 'router-a', 'task_id': second}})
        self.assertTrue(result['exclusive'])
        self.complete(exclusive)
        self.manager._schedule_once()
        self.assertEqual(self.state(third), 'RUNNING')

    def test_same_worker_and_other_router_stay_serial(self):
        first = self.open('first')
        self.send(first)
        queued = self.send(first, prompt='Follow-up in same thread')
        foreign = self.send(self.open('foreign', router='router-b'))
        self.manager._schedule_once()
        self.assertEqual(self.state(queued), 'QUEUED')
        self.assertEqual(self.state(foreign), 'QUEUED')

    def test_takeover_still_blocks_queued_writer(self):
        task = self.send(self.open('first'))
        self.manager.takeover('router-a', [str(self.project)], 'Owner asks Router to edit')
        self.manager._schedule_once()
        self.assertEqual(self.state(task), 'QUEUED')

    def test_independent_review_can_run_during_exclusive_writer(self):
        writer = self.open('writer')
        task = self.send(writer, exclusive=True)
        self.manager._schedule_once()
        reader = self.send(self.open('reader', permission='independent-review'))
        self.manager._schedule_once()
        self.assertEqual((self.state(task), self.state(reader)), ('RUNNING', 'RUNNING'))
        self.assertNotIn('commit -a', self.fake.started[-1][1]['input'][0]['text'])

    def test_cli_accepts_exclusive_for_open_and_send(self):
        self.assertTrue(parser().parse_args(['open', '--direction', 'Integration', '--exclusive']).exclusive)
        self.assertTrue(parser().parse_args(['send', 'id', '--text', 'Integrate', '--authorization', 'owner', '--exclusive']).exclusive)

    def edit_with_native_receipt(self, writer, after, human_steer=False):
        worker = writer['worker']['id']
        item = {'type': 'fileChange', 'id': after, 'status': 'completed'}
        path = self.project / 'AGENTS.md'
        before = path.read_text()
        diff = ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), n=3))
        item['changes'] = [{'path': str(path), 'kind': {'type': 'update', 'move_path': None}, 'diff': diff}]
        turn = self.fake.threads[worker]['turns'][-1]
        if not turn['items']:
            turn['items'].append({'type': 'userMessage', 'content': self.fake.started[-1][1]['input']})
        if human_steer:
            turn['items'].append({'type': 'userMessage', 'content': [{'type': 'text', 'text': 'Human edit'}]})
        path.write_text(after)
        self.manager.on_event({'method': 'item/completed', 'params': {
            'threadId': worker, 'turnId': turn['id'], 'item': item}})

    def test_owned_patch_allows_queue_to_reread_updated_knowledge(self):
        writer, reader = self.open('writer'), self.open('reader')
        self.send(writer)
        self.manager._schedule_once()
        queued = self.send(reader)
        self.edit_with_native_receipt(writer, 'Worker-updated rules.\n')
        self.manager._schedule_once()
        self.assertEqual(self.state(queued), 'RUNNING')
        self.assertIn('项目文件已由并行 Worker 更新', self.fake.started[-1][1]['input'][0]['text'])

    def test_human_input_during_peer_patch_verification_blocks_queue(self):
        writer, reader = self.open('writer'), self.open('reader')
        self.send(writer)
        self.manager._schedule_once()
        queued = self.send(reader)
        self.edit_with_native_receipt(writer, 'Worker-updated rules.\n')
        verify = self.manager.managed_knowledge_change

        def race(*args):
            self.assertTrue(verify(*args))
            self.fake.threads[reader['worker']['id']]['turns'].append({
                'id': 'desktop', 'status': 'completed',
                'items': [{'type': 'userMessage', 'content': [{'type': 'text', 'text': 'Changed intent'}]}]})
            return True

        with patch.object(self.manager, 'managed_knowledge_change', side_effect=race) as check:
            self.assertFalse(self.manager._dispatch(self.manager.store.task(queued)))
        check.assert_called_once()
        self.assertEqual(self.state(queued), 'BLOCKED')
        self.assertEqual(len(self.fake.started), 1)

    def test_external_edit_or_human_steer_still_blocks_queue(self):
        for case in ('missing_receipt', 'mixed_content', 'human_steer'):
            with self.subTest(case=case):
                writer, reader = self.open('writer'), self.open('reader')
                self.send(writer, prompt=case)
                self.manager._schedule_once()
                queued = self.send(reader, prompt=case)
                path = self.project / 'AGENTS.md'
                if case != 'missing_receipt':
                    self.edit_with_native_receipt(writer, f'{case}\n', human_steer=case == 'human_steer')
                if case != 'human_steer':
                    path.write_text(path.read_text() + 'External change.\n')
                self.manager._schedule_once()
                self.assertEqual(self.state(queued), 'BLOCKED')
                self.complete(writer)

    def test_native_patch_from_another_router_does_not_override_freshness(self):
        writer = self.open('writer', router='router-b')
        self.send(writer)
        self.manager._schedule_once()
        reader = self.send(self.open('reader'))
        self.edit_with_native_receipt(writer, 'Different Router changed this.\n')
        # Keep the original input in native history after completion.
        turn = self.fake.threads[writer['worker']['id']]['turns'][-1]
        inputs = list(turn['items'])
        self.fake.complete(writer['worker']['id'])
        turn['items'][:0] = inputs
        self.manager._schedule_once()
        self.assertEqual(self.state(reader), 'BLOCKED')

    def test_matching_patch_does_not_mask_head_or_external_turn_changes(self):
        def git(*args):
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args],
                           cwd=self.project, check=True, capture_output=True)

        git('init')
        git('add', 'AGENTS.md')
        git('commit', '-m', 'Initial state')
        writer = self.open('writer')
        self.send(writer)
        self.manager._schedule_once()
        for case in ('HEAD', 'external turn'):
            opened = self.open(case)
            reader = self.send(opened)
            self.edit_with_native_receipt(writer, f'Worker patch for {case}.\n')
            if case == 'HEAD':
                git('commit', '--allow-empty', '-m', 'Unattributed HEAD change')
            else:
                tid = opened['worker']['id']
                self.fake.threads[tid]['turns'].append({'id': 'desktop-turn', 'status': 'completed',
                    'items': [{'type': 'userMessage', 'content': [{'type': 'text', 'text': 'Changed intent'}]}]})
            # With scheduling, reconcile also leaves a Desktop-edited Worker in
            # external mode. Test the independent freshness check directly.
            self.assertFalse(self.manager._dispatch(self.manager.store.task(reader)))
            self.assertEqual(self.state(reader), 'BLOCKED', case)

    def test_exclusive_columns_migrate_without_losing_legacy_queue(self):
        worker = self.open('legacy')
        task = self.send(worker)
        database = self.manager.store.root / 'state.sqlite3'
        with sqlite3.connect(database) as db:
            db.execute('ALTER TABLE workers DROP COLUMN exclusive_default')
            db.execute('ALTER TABLE tasks DROP COLUMN exclusive')
            db.execute('ALTER TABLE tasks DROP COLUMN queue_context')
        with Store(database.parent) as upgraded:
            self.assertFalse(upgraded.worker(worker['worker']['id'])['exclusive_default'])
            migrated = upgraded.task(task)
            self.assertFalse(migrated['exclusive'])
            self.assertIsNone(migrated['queue_context'])
            self.assertEqual(migrated['state'], 'QUEUED')
        self.manager._schedule_once()
        self.assertEqual(self.state(task), 'RUNNING')
