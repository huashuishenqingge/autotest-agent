"""AUDIT-03: local server lifecycle and the distinction between demos and evidence."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from repair.fixtures import load_cases
from web import server


class WebAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_each_demo_describes_the_selected_fixture(self):
        expected = {
            'age_threshold': ('is_adult', 'age >= 18'),
            'take_first': ('take_first', 'range(min(n, len(items)))'),
            'sum_inclusive': ('sum_inclusive', 'range(1, n + 1)'),
        }
        cases, _, _ = load_cases()
        self.assertEqual(set(expected), {case['id'] for case in cases})
        for case in cases:
            key = case['id']
            with self.subTest(key=key), patch('web.server.time.sleep'):
                result = server.demo_runner({'case_id': key}, lambda: False)
                symbol, fix = expected[key]
                self.assertEqual(result['evidence'], 'simulated')
                self.assertIsNone(result['coverage'])
                self.assertIn('模拟', result['diagnosis'])
                self.assertIn(symbol, result['tests'])
                self.assertIn(symbol, result['diagnosis'])
                self.assertIn('--- a/app.py', result['diff'])
                self.assertIn('-' + case['sources']['app.py'].splitlines()[-1], result['diff'])
                self.assertIn(fix, result['diff'])
                cancelled = server.demo_runner({'case_id': key}, lambda: True)
                self.assertEqual(cancelled, {'status': 'cancelled', 'evidence': 'simulated'})

    def test_parent_contains_exact_saved_feedback_and_other_cases_do_not(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        server.import_saved_evidence(store)
        server.import_saved_evidence(store)
        tasks = store.list()
        self.assertEqual(len(tasks), 10)
        child = next(t for t in tasks if t['case_id'].endswith('-coverage-child'))
        parent_id = child['result']['workflow']['parent_task_id']
        for task in tasks:
            feedback = task['result'].get('feedback_child')
            if task['id'] == parent_id:
                self.assertEqual(feedback, child['result']['workflow'])
                self.assertEqual(feedback['task_id'], child['id'])
            else:
                self.assertIsNone(feedback)

    def test_orphan_and_conflicting_saved_results_do_not_leave_partial_imports(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        saved = json.loads((server.PROJECT_ROOT / 'evidence/p06-real-workflow.json').read_bytes())
        child = saved['feedback_child']
        child['parent_task_id'] = '0' * 32
        with patch.object(Path, 'read_bytes', return_value=json.dumps(saved).encode()):
            with self.assertRaises(ValueError):
                server.import_saved_evidence(store)
        self.assertEqual(store.list(), [])
        with patch('web.server.uuid.uuid4') as uid:
            uid.return_value.hex = child['task_id']
            task = store.create('age_threshold', 'demo')
        with self.assertRaises(ValueError):
            server.import_saved_evidence(store)
        self.assertEqual(store.list(), [task])

    def test_read_only_and_closed_services_never_cancel_tasks(self):
        for mode in ('evidence', 'demo'):
            with self.subTest(mode=mode):
                store = server.Store(self.root / mode / 'tasks.sqlite3')
                app = server.Application(store, mode=mode)
                if mode == 'demo':
                    app.close()
                task = store.create('take_first', 'demo')
                with self.assertRaises(ValueError):
                    app.cancel(task['id'])
                self.assertEqual(store.get(task['id']), task)

    def test_cancel_during_result_serialization_wins_over_worker_completion(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        app = server.Application(store, mode='real')
        task = app.submit({'case_id': 'age_threshold'})
        self.assertEqual(store.claim()['id'], task['id'])
        result = {'status': 'verified', 'workflow': {'status': 'verified'}}
        serialize = json.dumps
        acknowledged = []

        def cancel_then_serialize(*args, **kwargs):
            if not acknowledged:
                acknowledged.append(app.cancel(task['id']))
            return serialize(*args, **kwargs)

        with patch('web.server.json.dumps', side_effect=cancel_then_serialize):
            store.finish(task['id'], result)
        self.assertEqual(acknowledged[0]['cancel'], 1)
        saved = store.get(task['id'])
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['result']['status'], 'cancelled')
        self.assertEqual(saved['result']['workflow']['status'], 'verified')
        self.assertEqual(result['status'], 'verified')

    def test_late_completion_does_not_replace_terminal_status_or_result(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        for status in ('cancelled', 'interrupted', 'failed', 'succeeded'):
            with self.subTest(status=status):
                task = store.create('sum_inclusive', 'real')
                if status == 'cancelled':
                    store.cancel(task['id'])
                elif status == 'interrupted':
                    store.interrupt_queued()
                else:
                    store.claim()
                    store.finish(task['id'], {'status': 'verified' if status == 'succeeded' else 'failed'})
                previous = store.get(task['id'])
                self.assertEqual(previous['status'], status)
                store.finish(task['id'], {'status': 'verified', 'logs': ['late completion']})
                self.assertEqual(store.get(task['id']), previous)

    def test_stopping_before_feedback_keeps_parent_without_reporting_full_success(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        for shutdown in (False, True):
            with self.subTest(shutdown=shutdown), patch('models.adapter.Config.from_env'), \
                    patch('models.adapter.ModelClient') as client, \
                    patch('workflow.orchestrator.run_case') as execute, \
                    patch('workflow.orchestrator.feedback_case') as child:
                client.return_value.config.model = 'approved'
                client.return_value.list_models.return_value = ['approved']
                runner = server.real_runner('sha256:' + 'a' * 64, self.root, feedback=True)
                app = server.Application(store, mode='real', runner=runner)
                app.submit({'case_id': 'take_first'})
                task = store.claim()
                parent = {'status': 'verified', 'coverage': {'baseline': {}}}

                def finish_parent(*args, **kwargs):
                    if shutdown:
                        app.close()
                    else:
                        app.cancel(task['id'])
                    return parent

                execute.side_effect = finish_parent
                result = runner(task, lambda: app.stop.is_set() or bool(store.get(task['id'])['cancel']))
                store.finish(task['id'], result, interrupted=app.stop.is_set())
                saved = store.get(task['id'])
                execute.assert_called_once()
                child.assert_not_called()
                self.assertEqual(result['workflow'], parent)
                self.assertEqual(result['workflow']['status'], 'verified')
                self.assertIsNone(result['feedback_child'])
                self.assertEqual(result['status'], 'cancelled')
                self.assertEqual(saved['status'], 'interrupted' if shutdown else 'cancelled')

    def test_shared_assets_have_fixed_paths_and_correct_types(self):
        for path, mime in (('ui.js', 'text/javascript'), ('icons.svg', 'image/svg+xml'),
                           ('brand.svg', 'image/svg+xml')):
            with self.subTest(path=path):
                (self.root / path).write_bytes(b'asset')
                h = server.handler(None).__new__(server.handler(None))
                h.path = '/' + path
                h.boundary = lambda: True
                with patch.object(server, 'STATIC', self.root), patch.object(h, 'send') as send:
                    h.do_GET()
                self.assertEqual(send.call_args.args[:2], (200, b'asset'))
                self.assertEqual(send.call_args.args[2].split(';')[0], mime)

    def start_once(self, data, port):
        with patch.object(sys, 'argv', ['server', '--port', str(port), '--data', str(data)]), \
                patch.object(server.ThreadingHTTPServer, 'serve_forever'), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            server.main()

    def test_second_listener_with_a_different_directory_fails_before_database_recovery(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        queued = store.create('sum_inclusive', 'demo')
        # A pre-upgrade server could set SO_REUSEADDR on Windows.
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaises(SystemExit):
                self.start_once(self.root, port)
            self.assertEqual(store.get(queued['id']), queued)
        self.start_once(self.root, port)
        self.assertEqual(store.get(queued['id'])['status'], 'interrupted')

    def test_live_data_lease_blocks_restart_even_on_another_port(self):
        store = server.Store(self.root / 'tasks.sqlite3')
        queued = store.create('take_first', 'demo')
        with server.data_lease(self.root):
            with self.assertRaises(SystemExit):
                self.start_once(self.root, 0)
            self.assertEqual(store.get(queued['id']), queued)
        self.start_once(self.root, 0)
        self.assertEqual(store.get(queued['id'])['status'], 'interrupted')

    def test_cross_process_conflicts_leave_the_original_server_usable(self):
        # An independent Python process probes both startup paths. Fail if it
        # ever reaches the server loop, without leaving a test listener behind.
        probe = ('from web import server\n'
                 'server.LocalHTTPServer.serve_forever = lambda self: None\n'
                 'server.main()\n')
        with (patch.object(socket, 'getfqdn', side_effect=AssertionError('unexpected reverse DNS')),
              server.LocalHTTPServer(('127.0.0.1', 0), None) as original,
              server.data_lease(self.root)):
            self.assertEqual((original.server_name, original.server_port), original.server_address)
            for port, directory in ((original.server_port, self.root / 'other'), (0, self.root)):
                with self.subTest(port=port):
                    outcome = subprocess.run(
                        [sys.executable, '-c', probe, '--data', str(directory), '--port', str(port)],
                        capture_output=True, cwd=server.PROJECT_ROOT, timeout=15)
                    self.assertEqual(outcome.returncode, 2, outcome.stderr)
                    self.assertFalse((directory / 'tasks.sqlite3').exists())
            # A real exchange also works where getsockopt(SO_ACCEPTCONN) is unavailable.
            original.socket.settimeout(3)
            with socket.create_connection(original.server_address, timeout=3) as client:
                client.sendall(b'x')
                connection, peer = original.get_request()
                with connection:
                    connection.settimeout(3)
                    self.assertEqual(peer, client.getsockname())
                    self.assertEqual(connection.recv(1), b'x')

    def test_process_exit_allows_restart_without_manual_lock_deletion(self):
        script = (
            'from pathlib import Path\nimport os,sys\nfrom web.server import data_lease\n'
            'with data_lease(Path(sys.argv[1])):\n    os._exit(0)\n'
        )
        subprocess.run([sys.executable, '-c', script, str(self.root)], check=True,
                       cwd=server.PROJECT_ROOT, timeout=15)
        self.start_once(self.root, 0)
        self.start_once(self.root, 0)

    def test_legacy_pid_marker_is_only_migrated_after_owner_exit(self):
        marker = self.root / 'server.lock'
        marker.write_text(str(os.getpid()), encoding='ascii')
        with self.assertRaises(SystemExit):
            self.start_once(self.root, 0)
        self.assertEqual(marker.read_text('ascii'), str(os.getpid()))
        previous = subprocess.Popen([sys.executable, '-c', 'pass'])
        previous.wait(timeout=15)
        marker.write_text(str(previous.pid), encoding='ascii')
        self.start_once(self.root, 0)
        self.start_once(self.root, 0)

    def test_unknown_legacy_lock_is_not_overwritten(self):
        marker = self.root / 'server.lock'
        marker.write_bytes(b'unknown')
        with self.assertRaises(SystemExit):
            self.start_once(self.root, 0)
        self.assertEqual(marker.read_bytes(), b'unknown')
        self.assertFalse((self.root / 'tasks.sqlite3').exists())


if __name__ == '__main__':
    unittest.main()
