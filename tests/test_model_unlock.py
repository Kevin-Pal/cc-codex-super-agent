import contextlib
import io
import json
import unittest
from unittest.mock import patch

import test_model_precedence
from claude_codex_workflow.cli import main


class ModelUnlockTests(unittest.TestCase):
    setUp = test_model_precedence.ModelPrecedenceTests.setUp
    tearDown = test_model_precedence.ModelPrecedenceTests.tearDown
    opened = test_model_precedence.ModelPrecedenceTests.opened
    human = test_model_precedence.ModelPrecedenceTests.human
    view = test_model_precedence.ModelPrecedenceTests.view
    send = test_model_precedence.ModelPrecedenceTests.send
    start = test_model_precedence.ModelPrecedenceTests.start
    events = test_model_precedence.ModelPrecedenceTests.events

    def unlock(self, opened, **options):
        with patch('shutil.which', return_value=None):
            return self.manager.control(opened['worker']['id'], 'router-a', unlock_model=True,
                authorization=options.pop('authorization', 'synthetic human: "unlock this Worker"; source=test instruction'), **options)

    def test_unlock_without_tier_adopts_current_native_baseline_and_keeps_tier(self):
        opened = self.opened()
        self.human(opened)
        result = self.unlock(opened)
        self.assertTrue(result['unlocked'])
        settings = self.view(opened)['model_settings']
        self.assertEqual((settings['source'], settings['model'], settings['router_model']),
                         ('router', 'human-chosen-model', 'human-chosen-model'))
        self.assertEqual(settings['selected_model'], 'human-chosen-model')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')
        self.assertTrue(self.start(self.send(opened)))
        self.assertNotIn('model', self.fake.started[-1][1])
        payload = json.loads(self.events('human_model_unlocked')[0]['payload'])
        self.assertEqual(payload['previous']['source'], 'human')
        self.assertEqual(payload['new']['source'], 'router')
        self.assertIn('synthetic human', payload['authorization'])

    def test_unlock_with_tier_defers_native_change_until_next_dispatch(self):
        opened = self.opened()
        self.human(opened)
        self.assertTrue(self.unlock(opened, tier='easy')['unlocked'])
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'human-chosen-model')
        self.assertEqual(self.view(opened)['model_settings']['selected_model'], 'gpt-6-luna')
        with patch.object(self.manager, 'tier', side_effect=AssertionError('repeat unlock must not reselect')):
            self.assertFalse(self.unlock(opened, tier='xhard')['unlocked'])
        self.assertEqual(len(self.events('human_model_unlocked')), 1)
        self.assertTrue(self.start(self.send(opened)))
        self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6-luna')
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')

    def test_router_can_choose_without_override_after_unlock_and_desktop_relocks(self):
        opened = self.opened()
        self.human(opened)
        self.unlock(opened)
        self.assertTrue(self.start(self.send(opened, tier='easy')))
        self.fake.complete(opened['worker']['id'])
        self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))
        self.assertEqual(self.human(opened)['model_settings']['source'], 'human')
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='hard')

    def test_desktop_matching_pending_target_is_still_human_intervention(self):
        opened = self.opened()
        self.human(opened)
        self.unlock(opened, tier='easy')
        settings = self.human(opened, model='gpt-6-luna', effort='max')['model_settings']
        self.assertEqual(settings['model'], settings['selected_model'])
        self.assertEqual(settings['source'], 'human')
        with self.assertRaisesRegex(ValueError, 'override-human'):
            self.send(opened, tier='hard')

    def test_unlock_while_active_and_manual_or_paused_does_not_change_native_turn(self):
        for mode in ['manual', 'paused']:
            with self.subTest(mode=mode):
                opened = self.opened()
                self.start(self.send(opened, prompt=mode))
                self.human(opened)
                turn = self.fake.threads[opened['worker']['id']]['turns'][-1]['id']
                self.manager.control(opened['worker']['id'], 'router-a', mode)
                self.assertTrue(self.unlock(opened, tier='easy')['unlocked'])
                self.assertEqual(self.manager.store.worker(opened['worker']['id'])['mode'], mode)
                self.assertEqual(self.fake.threads[opened['worker']['id']]['turns'][-1]['id'], turn)
                self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'human-chosen-model')
                self.fake.complete(opened['worker']['id'])
                self.manager.control(opened['worker']['id'], 'router-a', 'automatic')
                self.manager.reconcile(self.manager.store.worker(opened['worker']['id']))

    def test_not_locked_is_noop_even_with_tier_and_does_not_write_events(self):
        opened = self.opened()
        before = self.manager.store.rows('SELECT * FROM events')
        with patch.object(self.manager, 'tier', side_effect=AssertionError('no-op must not select')):
            result = self.unlock(opened, tier='easy')
        self.assertFalse(result['unlocked'])
        self.assertEqual(result['status'], 'not_locked')
        self.assertEqual(self.manager.store.rows('SELECT * FROM events'), before)
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')

    def test_unobservable_unlocked_worker_is_noop_without_observation_events(self):
        opened = self.opened()
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        before = self.manager.store.rows('SELECT * FROM events')
        self.assertFalse(self.unlock(opened)['unlocked'])
        self.assertEqual(self.manager.store.rows('SELECT * FROM events'), before)

    def test_locked_unobservable_worker_keeps_lock_when_current_baseline_cannot_be_read(self):
        opened = self.opened()
        self.human(opened)
        self.fake.threads[opened['worker']['id']].pop('reasoningEffort')
        with self.assertRaisesRegex(ValueError, 'baseline'):
            self.unlock(opened)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.events('human_model_unlocked'), [])

    def test_unlock_and_pending_tier_survive_coordinator_recovery(self):
        from claude_codex_workflow.manager import Manager
        opened = self.opened()
        self.human(opened)
        self.unlock(opened, tier='easy')
        self.manager.close(); self.fake.closed = False
        self.manager = Manager(self.root / 'state', client=self.fake)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')
        self.assertTrue(self.start(self.send(opened)))
        self.assertEqual(self.fake.threads[opened['worker']['id']]['model'], 'gpt-6-luna')

    def test_unlock_and_event_are_atomic(self):
        import sqlite3
        from claude_codex_workflow.model_policy import unlock
        opened = self.opened()
        settings = self.human(opened)['model_settings']
        store = self.manager.store
        store.db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY
                                if action == sqlite3.SQLITE_INSERT and table == 'events' else sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                unlock(store, opened['worker']['id'], settings, ('gpt-6-luna', 'max'), 'easy', 'synthetic human unlock')
        finally:
            store.db.set_authorizer(None)
        self.assertEqual(self.view(opened)['model_settings']['source'], 'human')
        self.assertEqual(self.manager.store.worker(opened['worker']['id'])['tier'], 'hard')

    def test_blank_authorization_rejected_even_if_unlocked(self):
        opened = self.opened()
        for authorization in ['', ' ', None]:
            with self.assertRaisesRegex(ValueError, 'authorization'):
                self.unlock(opened, authorization=authorization)

    def test_unlock_detects_desktop_change_without_prior_sync(self):
        opened = self.opened()
        self.fake.threads[opened['worker']['id']].update(model='desktop-model', reasoningEffort='low')
        self.assertTrue(self.unlock(opened)['unlocked'])
        self.assertEqual(self.view(opened)['model_settings']['source'], 'router')
        self.assertEqual(self.view(opened)['model_settings']['router_model'], 'desktop-model')

    def test_cli_forwards_unlock_authorization_and_tier(self):
        with patch('claude_codex_workflow.cli.call', return_value={}) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['control', 'worker', '--router', 'router-a', '--unlock-model',
                                   '--tier', 'easy', '--authorization', 'synthetic human: unlock']), 0)
        self.assertTrue(call.call_args.args[1]['unlock_model'])
        self.assertEqual(call.call_args.args[1]['tier'], 'easy')
