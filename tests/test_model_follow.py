import json
import unittest
from unittest.mock import patch

import test_model_precedence
import test_workflow

from claude_codex_workflow.model_policy import router_applied


class ModelFollowTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened
    send = test_model_precedence.ModelPrecedenceTests.send
    view = test_model_precedence.ModelPrecedenceTests.view
    start = test_model_precedence.ModelPrecedenceTests.start
    events = test_model_precedence.ModelPrecedenceTests.events

    def add_sol(self, version='6.2', efforts=('high', 'xhigh')):
        models = self.manager.models()
        model = 'gpt-' + version + '-sol'
        if not any(row['model'] == model for row in models):
            models.append({'id': model, 'model': model, 'supportedReasoningEfforts': [
                {'reasoningEffort': effort} for effort in efforts]})
        return model

    def complete(self, worker):
        self.fake.complete(worker)
        self.manager.reconcile(self.manager.store.worker(worker))

    def test_router_follows_at_dispatch_preserves_effort_and_never_replays_stale_queue(self):
        opened = self.opened()
        worker = opened['worker']['id']
        # Desktop chose a lower effort. The human explicitly unlocked without a tier.
        self.fake.threads[worker]['reasoningEffort'] = 'high'
        self.manager.control(worker, 'router-a', unlock_model=True, authorization='Human: unlock, keep high')
        first = self.send(opened, key='first')
        second = self.send(opened, prompt='Queued followup')
        newer = self.add_sol()
        with patch('shutil.which', return_value=None):
            self.assertTrue(self.start(first))
            self.assertEqual(self.fake.started[-1][1]['model'], newer)
            self.assertEqual(self.fake.started[-1][1]['effort'], 'high')
            settings = self.view(opened)['model_settings']
            for field in ('model', 'router_model', 'selected_model'):
                self.assertEqual(settings[field], newer)
            self.assertEqual(settings['source'], 'router')
            self.assertEqual(self.send(opened, key='first')['task_id'], first['task_id'])
            self.complete(worker)
            self.assertTrue(self.start(second))
            self.assertNotIn('model', self.fake.started[-1][1])
            self.assertEqual(self.view(opened)['model_settings']['model'], newer)
        events = self.events('model_version_followed')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['task'], first['task_id'])
        self.assertEqual(json.loads(events[0]['payload']), {
            'previous': {'model': 'gpt-6.1-sol', 'effort': 'high'},
            'new': {'model': newer, 'effort': 'high'}, 'tier': 'hard'})

    def test_human_hint_is_read_only_and_unlock_with_tier_uses_latest_model(self):
        opened = self.opened()
        worker = opened['worker']['id']
        self.fake.threads[worker]['reasoningEffort'] = 'high'
        self.view(opened)  # Record the human decision before reading the hint.
        newer = self.add_sol()
        before = self.manager.store.rows('SELECT * FROM events')
        with patch('shutil.which', return_value=None):
            for view in (self.view(opened), self.manager.status(worker, 'router-a')):
                self.assertEqual(view['model_settings']['newer_version_available'], newer)
                self.assertEqual(view['model_settings']['source'], 'human')
            self.assertEqual(self.manager.store.rows('SELECT * FROM events'), before)
            self.assertTrue(self.start(self.send(opened)))
            self.assertNotIn('model', self.fake.started[-1][1])
            self.complete(worker)
            self.manager.control(worker, 'router-a', unlock_model=True, authorization='Human: unlock hard', tier='hard')
            self.assertTrue(self.start(self.send(opened, prompt='After unlock')))
            self.assertEqual(self.fake.started[-1][1]['model'], newer)
            self.assertEqual(self.fake.started[-1][1]['effort'], 'xhigh')
            self.assertFalse(self.events('model_version_followed'))

    def test_follow_skips_pin_downgrade_wrong_family_unparseable_and_unsupported_effort(self):
        opened = self.opened()
        worker = opened['worker']['id']
        new = self.add_sol(efforts=('high',))
        cases = [('gpt-6.1-sol', 'hard'), ('gpt-6-sol', 'hard'),
                 ('gpt-6-astra', 'hard'), ('gpt-6-luna', 'easy'),
                 (new, 'hard'), ('unversioned-sol', 'hard')]
        for i, (candidate, tier) in enumerate(cases):
            with self.subTest(candidate=candidate, tier=tier):
                self.manager.store.execute('UPDATE workers SET tier=? WHERE id=?', (tier, worker))
                with patch.object(self.manager, 'tier', return_value=(candidate, 'high')):
                    self.assertTrue(self.start(self.send(opened, prompt=f'Continue {i}')))
                self.assertNotIn('model', self.fake.started[-1][1])
                self.complete(worker)
        self.assertFalse(self.events('model_version_followed'))

    def test_follow_skips_temp_unknown_and_unobservable(self):
        self.manager.register_router('router-a', 'Data platform', str(self.project))
        with patch.object(self.manager, 'tier', return_value=('gpt-6.1-sol', 'xhigh')):
            temp = self.manager.open('router-a', 'Data platform', str(self.project), 'One-off', kind='temp')
        formal = self.opened()
        newer = self.add_sol()
        for opened, state in [(formal, 'unknown'), (formal, 'unobservable'), (temp, 'temp')]:
            with self.subTest(state=state):
                worker = opened['worker']['id']
                if state == 'unknown':
                    self.manager.store.execute('UPDATE worker_models SET router_model=NULL WHERE worker=?', (worker,))
                if state == 'unobservable':
                    router_applied(self.manager.store, worker, 'gpt-6.1-sol', 'xhigh')
                    self.fake.threads[worker].pop('reasoningEffort')
                with patch.object(self.manager, 'tier', return_value=(newer, 'xhigh')):
                    self.assertTrue(self.start(self.send(opened, prompt=state)))
                self.assertNotIn('model', self.fake.started[-1][1])
                self.complete(worker)
        self.assertFalse(self.events('model_version_followed'))

    def test_confirmed_xhard_follows_astra_and_explicit_hard_returns_to_sol(self):
        opened = self.opened()
        worker = opened['worker']['id']
        self.add_sol()
        with patch('shutil.which', return_value=None):
            upgrade = self.send(opened, tier='xhard', prompt='Enter the difficult phase')
            self.assertEqual(self.manager.store.worker(worker)['tier'], 'hard')
            self.assertTrue(self.start(upgrade))
            self.assertEqual(self.manager.store.worker(worker)['tier'], 'xhard')
            self.assertEqual(self.manager.status(worker, 'router-a')['registration']['tier'], 'xhard')
            self.complete(worker)
            self.manager.models().append({'id': 'gpt-6.2-astra', 'model': 'gpt-6.2-astra',
                'supportedReasoningEfforts': [{'reasoningEffort': 'xhigh'}]})
            self.assertTrue(self.start(self.send(opened, prompt='Continue the difficult phase')))
            self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6.2-astra')
            self.complete(worker)
            return_to_hard = self.send(opened, tier='hard', prompt='Resume ordinary work')
            self.assertEqual(self.manager.store.worker(worker)['tier'], 'xhard')
            self.assertTrue(self.start(return_to_hard))
            self.assertEqual(self.manager.store.worker(worker)['tier'], 'hard')
            self.assertEqual(self.fake.started[-1][1]['model'], 'gpt-6.2-sol')
            self.complete(worker)
            self.assertTrue(self.start(self.send(opened, prompt='Continue ordinary work')))
            self.assertNotIn('model', self.fake.started[-1][1])
        self.assertEqual(len(self.events('model_version_followed')), 1)

    def test_follow_failed_native_start_does_not_advance_baseline(self):
        opened = self.opened()
        newer = self.add_sol()
        task = self.send(opened)
        request = self.fake.request

        def fail_start(method, params):
            if method == 'turn/start':
                self.assertEqual(params['model'], newer)
                raise TimeoutError('uncertain native start')
            return request(method, params)

        with patch('shutil.which', return_value=None), patch.object(self.fake, 'request', side_effect=fail_start):
            self.assertTrue(self.start(task))
        self.assertEqual(self.view(opened)['model_settings']['selected_model'], 'gpt-6.1-sol')
        self.assertEqual(self.manager.store.task(task['task_id'])['state'], 'INCONCLUSIVE')
        self.assertFalse(self.events('model_version_followed'))

    def test_follow_event_failure_rolls_back_local_model_and_task_pair(self):
        opened = self.opened()
        worker = opened['worker']['id']
        self.add_sol()
        task = self.send(opened)
        with patch('shutil.which', return_value=None), patch(
                'claude_codex_workflow.model_policy._event', side_effect=OSError('event write failed')):
            self.assertTrue(self.start(task))
        stored = self.manager.store.one('SELECT * FROM worker_models WHERE worker=?', (worker,))
        self.assertEqual(stored['router_model'], 'gpt-6.1-sol')
        self.assertEqual(stored['selected_model'], 'gpt-6.1-sol')
        task_row = self.manager.store.task(task['task_id'])
        self.assertEqual(task_row['model'], 'gpt-6.1-sol')
        self.assertEqual(task_row['state'], 'INCONCLUSIVE')
        self.assertFalse(self.events('model_version_followed'))
