import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from web.server import Application, Store, handler, real_runner, import_saved_evidence


class WebTests(unittest.TestCase):
    def test_post_body_drain_has_absolute_deadline(self):
        from unittest.mock import Mock
        h=handler(None).__new__(handler(None))
        h.headers={'Content-Length':'4096','Content-Type':'application/json'}
        h.connection=Mock();h.rfile=Mock()
        h.rfile.read.return_value=b'x'*4096
        h.rfile.read1.return_value=b'x'
        h.boundary=lambda write: False
        with patch('web.server.time.monotonic',side_effect=[0,1,2,3,4,5]): h.do_POST()
        self.assertEqual(h.rfile.read1.call_count,4)

    def test_rejected_post_consumes_bounded_body_before_closing(self):
        from io import BytesIO
        from unittest.mock import Mock
        h=handler(None).__new__(handler(None))
        h.headers={'Content-Length':'2','Content-Type':'application/json'}
        h.rfile=BytesIO(b'{}')
        h.connection=Mock()
        h.boundary=lambda write: False
        h.do_POST()
        self.assertEqual(h.rfile.tell(),2)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'tasks.db')
        self.app = Application(self.store)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler(self.app))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.close()

    def request(self, path, body=None, headers=None):
        h = {'Content-Type': 'application/json', 'X-Task-Token': self.app.token}
        h.update(headers or {})
        request = Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read(), response.headers
        except HTTPError as e:
            return e.code, e.read(), e.headers

    def test_submit_query_download_and_persistence(self):
        status, body, _ = self.request('/api/tasks', {'case_id': self.app.cases[0]})
        self.assertEqual(status, 202)
        task = json.loads(body)
        status, body, headers = self.request('/api/tasks/' + task['id'] + '/download')
        self.assertEqual(status, 200)
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(json.loads(body)['mode'], 'demo')
        reopened = Store(self.store.path)
        self.assertEqual(reopened.get(task['id'])['status'], 'interrupted')

    def test_reject_foreign_origin_token_and_host(self):
        for h in ({'Origin': 'https://attacker.example'}, {'X-Task-Token': 'wrong'}, {'Host': 'attacker.example'}):
            self.assertEqual(self.request('/api/tasks', {'case_id': self.app.cases[0]}, h)[0], 403)
        self.assertEqual(self.store.list(), [])

    def test_schema_and_path_rejection(self):
        for body in ({'case_id': '../secret'}, {'case_id': self.app.cases[0], 'api_key': 'secret'}, [], None):
            if body is not None:
                self.assertEqual(self.request('/api/tasks', body)[0], 400)
        for path in ('/.env', '/api/tasks/../../.env', '/static/../server.py', '/api/tasks/' + 'a'*32):
            self.assertEqual(self.request(path)[0], 404)

    def test_cancel_queued_and_terminal_idempotence(self):
        task = self.app.submit({'case_id': self.app.cases[0]})
        self.assertEqual(self.request('/api/tasks/' + task['id'] + '/cancel', {})[0], 200)
        self.assertEqual(self.store.get(task['id'])['status'], 'cancelled')
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.cancel(task['id'])['status'], 'cancelled')

    def test_demo_finishes_and_identifies_synthetic_evidence(self):
        task = self.app.submit({'case_id': self.app.cases[0]})
        self.app.start()
        deadline = time.monotonic() + 4
        while self.store.get(task['id'])['status'] not in {'succeeded', 'failed'} and time.monotonic() < deadline:
            time.sleep(.03)
        result = self.store.get(task['id'])
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['result']['evidence'], 'simulated')
        self.assertIsNone(result['result']['coverage'])

    def test_running_cancel_and_failure_redaction(self):
        ready = threading.Event()
        def run(task, cancelled):
            ready.set()
            while not cancelled():
                time.sleep(.01)
            raise ValueError('private-secret')
        self.app.runner = run
        task = self.app.submit({'case_id': self.app.cases[0]})
        self.app.start()
        self.assertTrue(ready.wait(2))
        self.store.cancel(task['id'])
        deadline = time.monotonic() + 2
        while self.store.get(task['id'])['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.02)
        result = self.store.get(task['id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertNotIn('private-secret', json.dumps(result))

    def test_queue_bound(self):
        for _ in range(10):
            self.app.submit({'case_id': self.app.cases[0]})
        with self.assertRaises(ValueError):
            self.app.submit({'case_id': self.app.cases[0]})

    def test_service_stop_records_interrupted_without_user_cancellation(self):
        ready = threading.Event()
        def run(task, cancelled):
            ready.set()
            while not cancelled():
                time.sleep(.01)
            return {'status': 'cancelled'}
        self.app.runner = run
        task = self.app.submit({'case_id': self.app.cases[0]})
        self.app.start()
        self.assertTrue(ready.wait(2))
        self.app.close()
        saved = self.store.get(task['id'])
        self.assertEqual(saved['cancel'], 0)
        self.assertEqual(saved['status'], 'interrupted')
        reopened = Store(self.store.path)
        self.assertEqual(reopened.get(task['id'])['status'], 'interrupted')

    def test_static_and_info(self):
        for path in ('/', '/app.js', '/style.css', '/api/info'):
            status, body, headers = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn('nosniff', headers['X-Content-Type-Options'])
        info = json.loads(self.request('/api/info')[1])
        self.assertEqual(info['mode'], 'demo')
        self.assertEqual(len(info['cases']), 9)
        self.assertEqual(info['case_catalog_version'], 'p08c5-v1')
        self.assertEqual([r['case_id'] for r in info['case_catalog']], info['cases'])

    def test_reusing_one_directory_keeps_modes_separate(self):
        old = self.store.create('age_threshold', 'demo')
        self.app.mode = 'evidence'
        import_saved_evidence(self.store)
        records = json.loads(self.request('/api/tasks')[1])
        self.assertEqual(records['total'], 10)
        self.assertEqual({r['mode'] for r in records['tasks']}, {'evidence'})
        self.assertEqual(self.request('/api/tasks/' + old['id'])[0], 404)
        self.app.mode = 'real'
        self.assertEqual(json.loads(self.request('/api/tasks')[1])['total'], 0)
        self.assertEqual(self.request('/api/tasks/' + old['id'] + '/download')[0], 404)
        self.assertEqual(self.request('/api/tasks/' + old['id'] + '/cancel', {})[0], 404)
        self.assertEqual(self.store.get(old['id'])['status'], 'queued')
        self.app.mode = 'demo'
        self.assertEqual(json.loads(self.request('/api/tasks')[1])['tasks'][0]['id'], old['id'])

    def test_real_adapter_reuses_orchestrator_and_safety_check(self):
        # Adapter wiring only, no paid model or Docker execution.
        with patch('models.adapter.Config.from_env'), patch('models.adapter.ModelClient') as client, patch('workflow.orchestrator.run_case') as run:
            client.return_value.config.model = 'approved'
            client.return_value.list_models.return_value = ['approved']
            run.return_value = {'status': 'verified', 'events': []}
            callback = lambda: False
            result = real_runner('sha256:'+'a'*64, Path(self.tmp.name))(
                {'case_id': self.app.cases[0]}, callback)
            self.assertEqual(result['evidence'], 'real')
            self.assertIs(run.call_args.kwargs['cancelled'], callback)
            client.return_value.ensure_safe.assert_called_once_with(result)

    def test_saved_real_bundle_preserves_coverage_and_parent(self):
        import_saved_evidence(self.store)
        rows = self.store.list()
        self.assertEqual(len(rows), 10)
        parent = next(t for t in rows if t['case_id'] == 'age_threshold')
        child = next(t for t in rows if t['case_id'].endswith('-coverage-child'))
        self.assertEqual(parent['result']['evidence'], 'saved-real')
        self.assertEqual(parent['result']['coverage']['baseline']['lines'], {'covered': 3, 'total': 4})
        self.assertEqual(child['result']['workflow']['parent_task_id'], parent['result']['workflow']['task_id'])
        self.assertEqual(child['result']['coverage']['baseline']['lines']['covered'], 4)
        self.assertEqual(child['result']['coverage']['full-before']['lines']['covered'], 4)
        import_saved_evidence(self.store)
        self.assertEqual(len(self.store.list()), 10)

    def test_evidence_mode_rejects_writes(self):
        self.app.mode = 'evidence'
        self.assertEqual(self.request('/api/tasks', {'case_id': self.app.cases[0]})[0], 400)
        self.assertFalse(json.loads(self.request('/api/info')[1])['can_submit'])

    def test_unknown_database_version_rejected(self):
        with self.store.connect() as db:
            db.execute('PRAGMA user_version=99')
        with self.assertRaises(ValueError):
            Store(self.store.path)

    def test_cancel_before_real_adapter_does_not_read_credentials(self):
        with patch('models.adapter.Config.from_env') as config:
            result = real_runner('sha256:'+'a'*64, Path(self.tmp.name))(
                {'case_id': self.app.cases[0]}, lambda: True)
            self.assertEqual(result['status'], 'cancelled')
            config.assert_not_called()

    def test_feedback_adapter_uses_parent_and_propagates_child_failure(self):
        with patch('models.adapter.Config.from_env'), patch('models.adapter.ModelClient') as client, patch('workflow.orchestrator.run_case') as run, patch('workflow.orchestrator.feedback_case') as child:
            client.return_value.config.model = 'approved'
            client.return_value.list_models.return_value = ['approved']
            parent = {'status': 'verified', 'coverage': {'baseline': {'lines': {'covered': 3, 'total': 4}}}}
            failed_child = {'status': 'cancelled'}
            run.side_effect = [parent, failed_child]
            result = real_runner('sha256:'+'a'*64, Path(self.tmp.name), feedback=True)(
                {'case_id': self.app.cases[0]}, lambda: False)
            child.assert_called_once()
            self.assertIs(child.call_args.args[1], parent)
            self.assertTrue(run.call_args_list[0].args[0]['require_coverage'])
            self.assertEqual(result['status'], 'cancelled')
            self.assertEqual(result['coverage'], parent['coverage'])
            self.assertEqual(result['feedback_child'], failed_child)

    def test_non_ascii_and_oversized_tokens_return_forbidden(self):
        for token in ('é', 'a'*257):
            self.assertEqual(self.request('/api/tasks', {'case_id': self.app.cases[0]}, {'X-Task-Token': token})[0], 403)
        self.assertEqual(self.store.active_count(), 0)

    def test_summary_pagination_excludes_large_results(self):
        for i in range(30):
            task = self.store.create('age_threshold', 'demo')
            self.store.finish(task['id'], {'status': 'verified', 'logs': ['x'*10000]})
        status, body, _ = self.request('/api/tasks?limit=7&offset=7')
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(data['tasks']), 7)
        self.assertEqual(data['total'], 30)
        self.assertLess(len(body), 5000)
        self.assertTrue(all('result' not in row for row in data['tasks']))
        detail = json.loads(self.request('/api/tasks/'+data['tasks'][0]['id'])[1])
        self.assertEqual(len(detail['result']['logs'][0]), 10000)
        for query in ('limit=0', 'offset=-1', 'limit=101', 'limit=1&limit=2', 'unknown=1'):
            self.assertEqual(self.request('/api/tasks?'+query)[0], 400)

    def test_active_count_not_limited_by_recent_history(self):
        self.store.create('age_threshold', 'demo')
        for i in range(101):
            task = self.store.create('age_threshold', 'demo')
            self.store.finish(task['id'], {'status': 'verified'})
        self.assertEqual(self.store.active_count(), 1)

    def test_shutdown_waits_for_worker_persistence_and_blocks_submissions(self):
        ready, release, closed = threading.Event(), threading.Event(), threading.Event()
        def run(task, cancelled):
            ready.set()
            release.wait(5)
            return {'status': 'cancelled', 'logs': ['cleanup-completed']}
        self.app.runner = run
        task = self.app.submit({'case_id': self.app.cases[0]})
        self.app.start()
        self.assertTrue(ready.wait(2))
        queued = self.app.submit({'case_id': self.app.cases[0]})
        def close():
            self.app.close()
            closed.set()
        closer = threading.Thread(target=close)
        closer.start()
        try:
            self.assertFalse(closed.wait(2.2))
            with self.assertRaises(ValueError):
                self.app.submit({'case_id': self.app.cases[0]})
        finally:
            release.set()
            closer.join(3)
        self.assertTrue(closed.is_set())
        self.assertFalse(self.app.thread.is_alive())
        self.assertEqual(self.store.get(task['id'])['result']['logs'], ['cleanup-completed'])
        self.assertEqual(self.store.get(task['id'])['status'], 'interrupted')
        self.assertEqual(self.store.get(queued['id'])['status'], 'interrupted')


if __name__ == '__main__':
    unittest.main()
