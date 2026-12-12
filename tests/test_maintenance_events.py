import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_workflow

from claude_codex_workflow.cli import main
from claude_codex_workflow.service import dispatch


class MaintenanceEventTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    opened = test_workflow.WorkflowTests.opened

    def test_cli_resolves_each_direct_and_takeover_path_before_rpc(self):
        for cmd, flag, key in [('direct', [], 'paths'), ('takeover', ['--scope'], 'scope')]:
            with self.subTest(command=cmd), contextlib.redirect_stdout(io.StringIO()), \
                    patch('claude_codex_workflow.cli.call', return_value={}) as call:
                self.assertEqual(main([cmd, *flag, 'new/file.md', '--router', 'b', '--reason', 'update']), 0)
                self.assertEqual(call.call_args.args[1][key], [str(Path('new/file.md').resolve())])

    def test_rpc_never_resolves_relative_scope_against_daemon_workdir(self):
        for cmd, params in [('direct', {'paths': ['future.md']}), ('takeover', {'scope': ['future']})]:
            with self.subTest(command=cmd), self.assertRaisesRegex(ValueError, 'absolute'):
                dispatch(self.manager, {'operation': cmd, 'params': {'router': 'b', 'reason': 'scope', **params}})

    def test_sync_hides_ambiguous_foreign_history_preserves_same_tree_and_new_absolute_work(self):
        opened = self.opened()
        worker = opened['worker']['id']
        other = self.root / 'other'
        other.mkdir()
        self.manager.register_router('b', 'Other project', str(other))
        self.manager.register_router('c', 'Same project', str(self.project))
        path = str(self.project / 'new-deliverable')
        for router in ('b', 'c'):
            self.manager.store.event('router_direct', payload={'router': router, 'paths': [path]})
            self.manager.store.event('takeover_started', payload={'router': router, 'scope': [path]})
            self.manager.store.event('takeover_released', payload={'router': router, 'scope': [path]})
        initial = self.manager.sync(worker, 'router-a', history=True)
        self.assertEqual([e['router'] for e in initial['router_direct_work']], ['c'] * 3)
        # The original Router can still inspect its raw legacy audit events.
        self.assertEqual(len(dispatch(self.manager, {'operation': 'events', 'params': {'router': 'b'}})), 3)
        self.manager.direct('b', [path], 'Intentional absolute cross-project work')
        self.manager.takeover('b', [path], 'Intentional absolute cross-project work')
        self.manager.takeover('b', release=True)
        final = self.manager.sync(worker, 'router-a', history=True)
        self.assertEqual([e['router'] for e in final['router_direct_work']], ['c'] * 3 + ['b'] * 3)

    def test_scheduler_error_identifies_reconnect_socket_and_stage(self):
        self.fake.closed = True
        with patch.object(self.manager.stopped, 'wait', side_effect=[False, False, True]), \
                patch('claude_codex_workflow.manager.NativeClient', side_effect=FileNotFoundError(2, 'No such file')):
            self.manager._schedule()
        event = self.manager.store.one("SELECT payload FROM events WHERE kind='scheduler_error'")
        payload = json.loads(event['payload'])
        self.assertEqual(payload['phase'], 'reconnect')
        self.assertEqual(payload['native_socket'], self.manager.native_socket)
        self.assertIn('Errno 2', payload['error'])
