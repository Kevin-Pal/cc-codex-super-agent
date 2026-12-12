import contextlib
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_workflow
from claude_codex_workflow.cli import main
from claude_codex_workflow.hooks import context
from claude_codex_workflow.manager import Manager


class ModelPrecedenceTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened

    def view(self, opened):
        return self.manager.sync(opened['worker']['id'], 'router-a')

    def send(self, opened, **options):
        with patch('shutil.which', return_value=None):
            return self.manager.send(opened['worker']['id'], 'router-a',
                                     options.pop('prompt', 'Approved task'),
                                     options.pop('authorization', 'user 2026-11-09: "use xhard for this task"'),
                                     self.view(opened)['sync_token'], **options)

    def human(self, opened, model='human-chosen-model', effort='medium'):
        self.fake.threads[opened['worker']['id']].update(model=model, reasoningEffort=effort)
        return self.view(opened)

    def start(self, task):
        return self.manager._dispatch(self.manager.store.task(task['task_id']))

    def events(self, kind):
        return self.manager.store.rows('SELECT * FROM events WHERE kind=?', (kind,))

    def test_model_catalog_paginates_and_omits_hidden(self):
        requests = []

        def page(method, params):
            requests.append((method, params))
            if not params.get('cursor'):
                return {'data': [{'id': 'gpt-100-sol', 'hidden': True}], 'nextCursor': 'page2'}
            return {'data': [{'id': 'gpt-6.1-sol',
                              'supportedReasoningEfforts': [{'reasoningEffort': 'xhigh'}]}]}

        with patch('shutil.which', return_value=None), patch.object(self.fake, 'request', side_effect=page):
            self.assertEqual(self.manager.tier('hard'), ('gpt-6.1-sol', 'xhigh'))
            self.assertEqual(self.manager.tier('hard'), ('gpt-6.1-sol', 'xhigh'))
        self.assertEqual(requests, [('model/list', {'limit': 100, 'includeHidden': False}),
                                    ('model/list', {'limit': 100, 'includeHidden': False, 'cursor': 'page2'})])

    def test_failed_tier_selection_preserves_pending_human_input(self):
        opened = self.opened()
        self.fake.threads[opened['worker']['id']]['turns'].append({
            'id': 'desktop', 'status': 'completed',
            'items': [{'type': 'userMessage', 'content': [{'type': 'text', 'text': 'Changed intent'}]}]})
        before = self.view(opened)['recent_turns']
        self.assertEqual([turn['id'] for turn in before], ['desktop'])
        with patch.object(self.manager, 'tier', side_effect=ValueError('unavailable')):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                self.send(opened, tier='xhard')
        self.assertEqual(self.view(opened)['recent_turns'], before)
        self.assertEqual(self.events('external_acknowledged'), [])

    def test_detect_model_or_effort_change_once_and_show_status_hook(self):
        opened = self.opened()
        policy = self.human(opened)['model_settings']
        self.assertEqual((policy['source'], policy['model'], policy['effort']),
                         ('human', 'human-chosen-model', 'medium'))
        self.assertIsNotNone(policy['detected_at'])
        self.view(opened)
        self.assertEqual(len(self.events('human_model_detected')), 1)
        status = self.manager.status(opened['worker']['id'], 'router-a')
        self.assertEqual(status['model_settings']['source'], 'human')
        with patch('claude_codex_workflow.hooks.call', return_value=self.manager.context('router-a', 'Data platform', str(self.project))), contextlib.redirect_stdout(io.StringIO()) as output:
            context({'session_id': 'router-a', 'cwd': str(self.project)})
        text = output.getvalue()
        self.assertIn('human model: human-chosen-model/medium', text)

    def test_human_default_dispatch_inherits_native_without_model_fields(self):
        opened = self.opened()
        self.human(opened)
        self.assertTrue(self.start(self.send(opened)))
        params = self.fake.started[-1][1]
        self.assertNotIn('model', params)
        self.assertNotIn('effort', params)
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'human-chosen-model')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')

    def test_explicit_tier_rejected_without_human_override(self):
        opened = self.opened()
        self.human(opened)
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='easy')
        self.assertEqual(self.manager.store.rows('SELECT id FROM tasks'), [])

    def test_override_is_applied_and_audited_only_after_native_ack(self):
        opened = self.opened()
        self.human(opened)
        task = self.send(opened, tier='xhard', override_human=True)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.events('human_model_overridden'), [])
        self.assertTrue(self.start(task))
        self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6-astra')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        event = json.loads(self.events('human_model_overridden')[0]['payload'])
        self.assertIn('user 2026-11-09', event['authorization'])
        self.assertEqual(event['previous']['model'], 'human-chosen-model')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'xhard')

    def test_cancelled_override_does_not_clear_human_settings(self):
        opened = self.opened()
        self.human(opened)
        task = self.send(opened, tier='easy', override_human=True)
        self.manager.cancel(task['task_id'], 'router-a')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.events('human_model_overridden'), [])

    def test_override_needs_tier_and_nonempty_authorization(self):
        opened = self.opened()
        self.human(opened)
        with self.assertRaises(ValueError):
            self.send(opened, override_human=True)
        with self.assertRaises(ValueError):
            self.send(opened, tier='easy', override_human=True, authorization=' ')

    def test_router_tier_and_resolved_pair_persist_across_followups(self):
        opened = self.opened()
        first = self.send(opened, tier='easy')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')
        self.assertTrue(self.start(first))
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'easy')
        self.fake.complete(opened['worker']['id'])
        self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        with patch.object(self.manager, 'tier', return_value=('gpt-6-luna', 'max')):
            second = self.send(opened, prompt='Follow up')
            self.assertTrue(self.start(second))
        self.assertEqual(self.manager.store.task(second['task_id'])['model'], 'gpt-6-luna')
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')

    def test_router_model_change_does_not_stale_its_own_queued_followup(self):
        opened = self.opened()
        first = self.send(opened, tier='easy')
        second = self.send(opened, prompt='Queued followup')
        self.assertTrue(self.start(first))
        self.fake.complete(opened['worker']['id'])
        self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        self.assertTrue(self.start(second))
        self.assertEqual(self.events('human_model_detected'), [])

    def test_human_change_while_queued_blocks_router_override(self):
        opened = self.opened()
        task = self.send(opened, tier='easy')
        self.human(opened)
        self.assertFalse(self.start(task))
        self.assertEqual(self.manager.store.task(task['task_id'])['state'], 'BLOCKED')
        self.assertEqual(self.fake.started, [])

    def test_active_turn_is_not_switched_and_manual_paused_still_block(self):
        opened = self.opened()
        self.start(self.send(opened))
        self.human(opened)
        with self.assertRaisesRegex(ValueError, 'active'):
            self.send(opened, tier='easy', override_human=True)
        queued = self.send(opened, prompt='After current turn')
        self.assertFalse(self.start(queued))
        self.assertEqual(len(self.fake.started), 1)
        for mode in ['manual', 'paused']:
            self.manager.store.execute('UPDATE workers SET mode=? WHERE id=?', (mode, opened['worker']['id']))
            with self.assertRaisesRegex(ValueError, 'human control|paused'):
                self.send(opened, prompt=mode)

    def test_temporary_worker_has_the_same_model_policy(self):
        opened = self.opened(kind='temp')
        self.human(opened)
        self.assertEqual(self.manager.status(opened['worker']['id'], 'router-a')['model_settings']['source'], 'human')
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='easy')
        self.assertTrue(self.start(self.send(opened)))
        self.assertNotIn('model', self.fake.started[-1][1])

    def test_effort_only_and_null_default_are_human_settings(self):
        opened = self.opened()
        policy = self.human(opened, model='gpt-6.1-sol', effort=None)['model_settings']
        self.assertEqual(policy['source'], 'human')
        self.assertIsNone(policy['effort'])
        self.assertTrue(self.start(self.send(opened)))
        self.assertNotIn('effort', self.fake.started[-1][1])

    def test_missing_native_fields_inherit_without_refusing_dispatch(self):
        opened = self.opened()
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        task = self.send(opened)
        self.assertFalse(task['model_settings']['observable'])
        self.assertIn('cannot confirm', task['model_settings']['warning'])
        status = self.manager.status(opened['worker']['id'], 'router-a')['model_settings']
        self.assertFalse(status['observable'])
        self.assertIn('cannot confirm', status['warning'])
        self.assertTrue(self.start(task))
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertNotIn('effort', self.fake.started[-1][1])

    def test_missing_fields_after_enqueue_do_not_block_or_apply_pending_tier_on_ordinary_send(self):
        opened = self.opened()
        self.send(opened, tier='easy', prompt='Earlier selection')
        ordinary = self.send(opened, prompt='Ordinary followup')
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        self.assertTrue(self.start(ordinary))
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertEqual(self.manager.store.task(ordinary['task_id'])['state'], 'RUNNING')

    def test_ordinary_retry_after_fields_disappear_returns_original_task(self):
        opened = self.opened()
        first = self.send(opened)
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        retry = self.send(opened)
        self.assertEqual(first['task_id'], retry['task_id'])
        self.assertFalse(retry['model_settings']['observable'])
        self.assertEqual(len(self.manager.store.rows('SELECT id FROM tasks')), 1)
        self.assertTrue(self.start(retry))
        self.assertNotIn('model', self.fake.started[-1][1])

    def test_unobservable_explicit_tier_is_allowed_and_audited_once(self):
        opened = self.opened()
        self.human(opened)
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='hard')
        task = self.send(opened, tier='hard', override_human=True, key='unobservable-selection', authorization='synthetic human: "use hard"; source=test fixture')
        self.send(opened, tier='hard', override_human=True, key='unobservable-selection', authorization='synthetic human: "use hard"; source=test fixture')
        self.assertFalse(task['model_settings']['observable'])
        self.assertEqual(len(self.events('model_tier_selected_unobservable')), 1)
        event = json.loads(self.events('model_tier_selected_unobservable')[0]['payload'])
        self.assertEqual(event['model'], 'gpt-6.1-sol')
        self.assertTrue(self.start(task))
        self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6.1-sol')

    def test_queued_explicit_selection_survives_missing_metadata(self):
        opened = self.opened()
        task = self.send(opened, tier='easy')
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        self.assertTrue(self.start(task))
        self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6-luna')
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        self.assertFalse(self.view(opened)['model_settings']['observable'])

    def test_no_router_baseline_is_unknown_and_tier_does_not_need_override(self):
        opened = self.opened()
        self.manager.store.execute('DELETE FROM worker_models')
        policy = self.view(opened)['model_settings']
        self.assertEqual(policy['source'], 'unknown')
        self.assertEqual(self.human(opened)['model_settings']['source'], 'unknown')
        self.assertEqual(self.events('human_model_detected'), [])
        with patch('claude_codex_workflow.hooks.call', return_value=self.manager.context('router-a', 'Data platform', str(self.project))), contextlib.redirect_stdout(io.StringIO()) as output:
            context({'session_id': 'router-a', 'cwd': str(self.project)})
        self.assertNotIn('human model:', output.getvalue())
        task = self.send(opened, tier='easy')
        self.assertTrue(self.start(task))
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')
        self.assertEqual(self.human(opened)['model_settings']['source'], 'human')

    def test_unknown_ordinary_send_inherits_without_inventing_router_baseline(self):
        opened = self.opened()
        self.manager.store.execute('DELETE FROM worker_models')
        self.assertTrue(self.start(self.send(opened)))
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertEqual(self.view(opened)['model_settings']['source'], 'unknown')

    def test_legacy_worker_infers_router_baseline_from_dispatched_task(self):
        opened = self.opened()
        self.start(self.send(opened))
        self.fake.complete(opened['worker']['id'])
        self.manager.store.execute('DELETE FROM worker_models')
        self.assertEqual(self.human(opened)['model_settings']['source'], 'human')

    def test_human_marker_survives_recovery(self):
        opened = self.opened()
        self.human(opened)
        self.manager.close()
        self.fake.closed = False
        self.manager = Manager(self.root / 'state', client=self.fake)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertTrue(self.start(self.send(opened)))
        self.assertNotIn('model', self.fake.started[-1][1])

    def test_cli_forwards_override_flag_and_authorization(self):
        with patch('claude_codex_workflow.cli.call', return_value={}) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['send', 'worker', '--router', 'router-a', '--text', 'Task',
                                   '--tier', 'easy', '--override-human', '--authorization', 'user said: use easy']), 0)
        self.assertTrue(call.call_args.args[1]['override_human'])
        self.assertEqual(call.call_args.args[1]['authorization'], 'user said: use easy')

    def test_model_change_after_last_read_is_inherited_by_ordinary_send(self):
        opened = self.opened()
        task = self.send(opened)
        request = self.fake.request
        def race(method, params):
            if method == 'turn/start':
                self.fake.threads[opened['worker']['id']].update(model='late-human-model', reasoningEffort='low')
            return request(method, params)
        with patch.object(self.fake, 'request', side_effect=race):
            self.assertTrue(self.start(task))
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'late-human-model')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')

    def test_stale_override_does_not_cover_a_newer_human_selection(self):
        opened = self.opened()
        self.human(opened)
        task = self.send(opened, tier='easy', override_human=True)
        self.human(opened, model='new-human-model')
        self.assertFalse(self.start(task))
        self.assertEqual(self.events('human_model_overridden'), [])
        self.assertEqual(self.fake.started, [])

    def test_human_instruction_pins_router_and_unknown_sources_until_next_human_decision(self):
        self.manager.register_router('router-a', 'Data platform', str(self.project))
        for original in ['router', 'unknown']:
            with self.subTest(source=original):
                # Use a separate fake thread but retain the same project authority.
                with patch('shutil.which', return_value=None):
                    opened = self.manager.open('router-a', 'Data platform', str(self.project), original,
                                               stream='pin-'+original)
                if original == 'unknown':
                    self.manager.store.execute('DELETE FROM worker_models WHERE worker=?', (opened['worker']['id'],))
                self.assertEqual(self.view(opened)['model_settings']['source'], original)
                task = self.send(opened, tier='easy', override_human=True, authorization='synthetic human: "use easy"; source=test fixture')
                self.assertTrue(self.start(task))
                self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
                self.assertEqual(self.view(opened)['model_settings']['model'], 'gpt-6-luna')
                self.fake.complete(opened['worker']['id'])
                self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
                with self.assertRaisesRegex(ValueError, 'override-human'):
                    self.send(opened, prompt='Unauthorized reselection', tier='hard')
                again = self.send(opened, prompt='New explicit human decision', tier='xhard', override_human=True)
                self.assertTrue(self.start(again))
                self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
                self.fake.complete(opened['worker']['id'])
                self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        self.assertEqual(len(self.events('human_model_overridden')), 4)

    def test_human_instruction_lock_survives_recovery_and_default_send_inherits(self):
        opened = self.opened()
        self.start(self.send(opened, tier='easy', override_human=True, authorization='synthetic human: "use easy"; source=test fixture'))
        self.fake.complete(opened['worker']['id'])
        self.manager.close(); self.fake.closed = False
        self.manager = Manager(self.root / 'state', client=self.fake)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='hard')
        self.assertTrue(self.start(self.send(opened, prompt='Inherit after restart')))
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertNotIn('effort', self.fake.started[-1][1])
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'gpt-6-luna')

    def test_explicit_human_instruction_pins_even_when_tier_matches_router_baseline(self):
        opened = self.opened()
        self.assertTrue(self.start(self.send(opened, tier='hard', override_human=True, authorization='synthetic human: "use hard"; source=test fixture')))
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.fake.complete(opened['worker']['id'])
        self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='easy')

    def test_cancelled_human_instruction_cannot_reappear_as_unlocked_router_selection(self):
        opened = self.opened()
        request = self.send(opened, tier='easy', override_human=True,
                            authorization='synthetic human: "use easy"; source=test fixture')
        ordinary = self.send(opened, prompt='Ordinary continuation')
        self.manager.cancel(request['task_id'], 'router-a')
        self.assertTrue(self.start(ordinary))
        self.assertNotIn('model', self.fake.started[-1][1])
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'gpt-6.1-sol')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')

    def test_uncertain_override_keeps_human_protection(self):
        opened = self.opened()
        self.human(opened)
        task = self.send(opened, tier='easy', override_human=True)
        request = self.fake.request
        def timeout(method, params):
            response = request(method, params)
            if method == 'turn/start':
                raise TimeoutError('Acknowledgement lost')
            return response
        with patch.object(self.fake, 'request', side_effect=timeout):
            self.start(task)
        self.assertEqual(self.manager.store.task(task['task_id'])['state'], 'INCONCLUSIVE')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.events('human_model_overridden'), [])

    def test_later_queued_selection_is_not_lost_when_earlier_one_starts(self):
        opened = self.opened()
        first = self.send(opened, tier='easy')
        second = self.send(opened, tier='xhard', prompt='Next cycle')
        for task in [first, second]:
            self.assertTrue(self.start(task))
            self.fake.complete(opened['worker']['id'])
            self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        followup = self.send(opened, prompt='Follow up next cycle')
        self.assertEqual(self.manager.store.task(followup['task_id'])['model'], 'gpt-6-astra')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'xhard')

    def test_idempotency_rejection_does_not_change_saved_selection(self):
        opened = self.opened()
        chosen = self.send(opened, tier='easy', key='stable-key')
        with self.assertRaisesRegex(ValueError, 'different model'):
            self.send(opened, tier='xhard', key='stable-key')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')
        self.assertTrue(self.start(chosen))
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'easy')
        self.assertEqual(self.view(opened)['model_settings']['selected_model'], 'gpt-6-luna')

    def test_old_schema_migrates_without_losing_tasks_or_human_changes(self):
        opened = self.opened()
        task = self.send(opened)
        self.start(task)
        self.fake.complete(opened['worker']['id'])
        self.manager.close()
        with sqlite3.connect(self.root / 'state/state.sqlite3') as db:
            db.execute('DROP TABLE worker_models')
            db.execute('ALTER TABLE tasks DROP COLUMN model_source')
            db.execute('ALTER TABLE tasks DROP COLUMN override_human')
            db.execute('ALTER TABLE tasks DROP COLUMN requested_tier')
        self.fake.closed = False
        self.fake.threads[opened['worker']['id']].update(model='post-upgrade-human-model')
        self.manager = Manager(self.root / 'state', client=self.fake)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.manager.store.one("SELECT value FROM meta WHERE key='schema'")['value'], '1')
        self.assertEqual(self.manager.store.task(task['task_id'])['model'], 'gpt-6.1-sol')

    def test_override_marker_and_audit_event_are_atomic(self):
        from claude_codex_workflow.model_policy import router_applied, stored
        opened = self.opened()
        self.human(opened)
        task = self.send(opened, tier='easy', override_human=True)
        store = self.manager.store
        store.db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY
                                if action == sqlite3.SQLITE_INSERT and table == 'events' else sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                router_applied(store, opened['worker']['id'], 'gpt-6-luna', 'max', store.task(task['task_id']))
        finally:
            store.db.set_authorizer(None)
        self.assertEqual(stored(store, opened['worker']['id'])['source'], 'human')
        self.assertEqual(self.events('human_model_overridden'), [])
