"""P08D-6 tests. All HTTP runners and clients here are doubles; no billable calls."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPMessage
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from experiments.runtime_v2 import IMAGE
from repair.fixtures import PROJECT_ROOT
from web import projects
from web.server import Application, Store, handler


class CatalogTests(unittest.TestCase):
    def test_approved_targets_match_public_experiment(self):
        from web.experiments import dataset
        data = dataset()
        catalog = projects.catalog()
        self.assertEqual([p['id'] for p in catalog], list(data.projects))
        self.assertTrue(all(len(p['tasks']) == 6 for p in catalog))
        self.assertEqual({p['url'] for p in catalog}, {p['url'] for p in data.projects.values()})
        tasks = {t['id']: t for p in catalog for t in p['tasks']}
        self.assertEqual(set(tasks), set(data.tasks))
        self.assertEqual(len({t['path'] for t in tasks.values()}), 12)
        self.assertEqual({t['id']: t['defect_type'] for t in tasks.values()},
                         {r['task_id']: r['defect_type'] for r in data.rows})
        for p in catalog:
            self.assertEqual(p['commit'], data.projects[p['id']]['commit'])
            for t in p['tasks']:
                original = data.tasks[t['id']]
                self.assertEqual(original['project_id'], p['id'])
                self.assertEqual({k: t[k] for k in original['target']}, original['target'])
                self.assertTrue(t['title'] and t['example'] and t['explanation'])
        self.assertNotRegex(json.dumps(catalog), 'holdout|mutation|reference_source|input_digest|config_files')

    def test_changed_catalog_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = ['evidence/p08b-v2-freeze.json', 'experiments/projects.json',
                     'experiments/p08b-v2-tasks.json', 'validation/p08b-v2-evaluation.json']
            for name in paths:
                (root/name).parent.mkdir(exist_ok=True)
                shutil.copyfile(PROJECT_ROOT/name, root/name)
            self.assertEqual(projects.catalog(root), projects.catalog())
            for name in paths:
                with self.subTest(name=name):
                    before = (root/name).read_bytes()
                    (root/name).write_bytes(before + b' ')
                    with self.assertRaises(ValueError):
                        projects.catalog(root)
                    (root/name).write_bytes(before)

    def test_unknown_input_set_cannot_reach_model(self):
        with patch('web.projects.load_formal_tasks', return_value=()), patch('web.projects.ModelClient') as model:
            with self.assertRaises(ValueError):
                projects.load_inputs()
            model.assert_not_called()

    def test_interactive_runner_refuses_missing_or_changed_image_before_model_access(self):
        with patch('web.projects.Config') as config, patch('web.projects.ModelClient') as model, \
                patch('web.projects.load_inputs', return_value={}), patch('subprocess.run') as docker:
            for result in (subprocess.CompletedProcess([], 0, 'sha256:'+'0'*64),
                           subprocess.CalledProcessError(1, 'docker'), FileNotFoundError('private path'),
                           subprocess.TimeoutExpired('docker', 20)):
                with self.subTest(kind=type(result).__name__):
                    docker.side_effect = [result]
                    with self.assertRaisesRegex(ValueError, '镜像') as rejected:
                        projects.project_runner(Path('unused'))
                    self.assertNotIn('private', str(rejected.exception))
                    self.assertEqual(docker.call_args.args[0], ['docker','image','inspect',IMAGE,'--format','{{.Id}}'])
            model.assert_not_called()
            config.from_env.assert_not_called()


def execution(passed=1, failed=0):
    return dict(artifact_directory='private-folder', cleanup_ok=True, run=dict(
        run_id='a'*32, passed=passed, failed=failed, errors=0, skipped=0,
        exit_code=int(bool(failed)), failure={'kind': 'test_assertion', 'message': 'private-note'}
        if failed else None, artifacts=['private-file']))


class ProjectResultTests(unittest.TestCase):
    def setUp(self):
        self.project = projects.catalog()[0]
        self.task = self.project['tasks'][0]
        self.identity = self.task['id']
        self.job = {'case_id': self.identity, 'id': 'c'*32}
        self.stage = execution()
        self.completion = {'model': 'visible-model', 'usage': {'total_tokens': 15, 'secret': 'private-usage'}}
        self.report = dict(
            case_id=self.identity, run_id=self.job['id'], input_revision='experiment-sha256:xyz',
            status='verified', group='B1', stage='generated-only', scope=projects.WEB_SCOPE,
            elapsed_seconds=12.5, image_id=IMAGE,
            executions=[dict(label='baseline', result=self.stage),
                        dict(label='reference-1', result=execution(3)),
                        dict(label='round-1', result=execution(2, 1))],
            rounds=[dict(round=1, generation=dict(files=[dict(path='tests/generated/test_x.py',
                                                              content='assert True')], rationale='reason'),
                         model_candidate={'extra': 'private-candidate'}, completion=self.completion)],
            repair=dict(status='verified', initial_failure=execution(2, 1), reproduction=execution(2, 1),
                        final_sources={'private-code': 'private-text'}, independent_validation=execution(4),
                        attempts=[dict(attempt=1, visible_run=execution(3), proposal=dict(diagnosis='diagnosis',
                                       files=[{'content': 'private-proposal'}]),
                                       completion=self.completion, patch_diff='--- a/x.py\n+++ b/x.py\n')]),
            coverage={'baseline': {'lines': {'covered': 1, 'total': 2}, 'branches': {'covered': 1, 'total': 3},
                                   'files': {'private-source': []}}, 'reference-1': {'files': {'private-ref': []}}})

    def test_only_public_fields_reach_task_or_download(self):
        result = projects.public_run(self.report, self.project, self.task)
        self.assertEqual(result['evidence'], 'real-project')
        self.assertEqual(result['origin'], 'injected')
        self.assertEqual(result['project']['commit'], self.project['commit'])
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['semantic'], 'pending')
        self.assertEqual(result['tests'][0]['content'], 'assert True')
        self.assertEqual(result['rationale'], 'reason')
        self.assertIn('--- a/x.py', result['patch_diff'])
        self.assertEqual(result['diagnosis'], 'diagnosis')
        self.assertEqual(result['stages'][-1]['label'], 'independent')
        self.assertEqual(result['stages'][-1]['passed'], 4)
        self.assertEqual(result['stages'][2]['failed'], 1)
        self.assertEqual([c['usage']['total_tokens'] for c in result['calls']], [15, 15])
        self.assertEqual(set(result['coverage']), {'baseline'})
        self.assertNotIn('private-', json.dumps(result))

    def test_generation_failure_is_preserved_without_fabricated_calls(self):
        self.report.update(status='invalid_test_oracle', repair=None, rounds=[{'generation': {'files': []}}])
        result = projects.public_run(self.report, self.project, self.task)
        self.assertEqual(result['status'], 'invalid_test_oracle')
        self.assertEqual(result['semantic'], 'not_verified')
        self.assertEqual(result['calls'], [])
        self.assertFalse(result['patch_diff'])
        self.assertFalse(result['tests'])
        self.assertFalse(any(s['label'] == 'independent' for s in result['stages']))

    def test_after_rollback_rerun_is_exported_with_its_own_counts(self):
        self.report['status'] = 'repair_restored_state_not_repairable'
        self.report['repair'].update(independent_validation=None, status='restored_state_not_repairable')
        last = execution(0)
        last['run'].update(exit_code=125, failure={'kind':'environment'}, run_id='f'*32)
        self.report['repair']['attempts'][0].update(visible_run=execution(2,1),
            original_regression_run=execution(2), rollback_ok=True, refreshed_failure=last)
        out = projects.public_run(self.report, self.project, self.task)
        self.assertEqual([s['label'] for s in out['stages'][-3:]], ['visible','regression','after-rollback'])
        self.assertEqual(out['stages'][-1]['run_id'], 'f'*32)
        self.assertEqual((out['stages'][-1]['exit_code'], out['stages'][-1]['passed']), (125,0))
        self.assertNotIn('private-', json.dumps(out))

    def test_verified_requires_nonempty_successful_independent_run(self):
        for bad in (None, execution(0), execution(1, 1), dict(execution(), cleanup_ok=False)):
            self.report['repair']['independent_validation'] = bad
            with self.assertRaises(ValueError):
                projects.public_run(self.report, self.project, self.task)

    def test_runner_uses_one_approved_target_and_fixed_runtime(self):
        case = {'id': self.identity, 'target': (self.task['path'], self.task['qualified_name'])}
        validation = {'holdout_tests': {'private-test': 'private'}}
        record = dict(case=case, validation=validation, provenance={'task': {'project_id': self.project['id']}})
        inputs = {self.identity: (record, ('approved-notes',))}
        with patch('web.projects.load_inputs', return_value=inputs), patch('web.projects.Config') as config, \
                patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, IMAGE+'\n')), \
                patch('web.projects.ModelClient') as client, \
                patch('web.projects.run_experiment', return_value=self.report) as run:
            config.from_env.return_value.model = 'visible-model'
            model = client.return_value
            model.list_models.return_value = ['visible-model']
            runner = projects.project_runner(Path('unused'))
            self.assertEqual(runner(self.job, lambda: True)['status'], 'cancelled')
            client.assert_not_called()
            with self.assertRaises(ValueError):
                runner(dict(self.job, case_id='arbitrary'), lambda: False)
            client.assert_not_called()
            output = runner(self.job, lambda: False)
            self.assertEqual(output['status'], 'verified')
            self.assertEqual(run.call_args.args, (case, validation))
            options = run.call_args.kwargs
            self.assertEqual((options['image_id'], options['run_id']), (IMAGE, self.job['id']))
            self.assertEqual((options['group'], options['scope']), ('B1', projects.WEB_SCOPE))
            self.assertEqual(options['project_info'], ('approved-notes',))
            self.assertNotIn('private', json.dumps(output))
            model.ensure_safe.assert_called_with(output)
            model.list_models.return_value = []
            with self.assertRaises(ValueError):
                runner(self.job, lambda: False)
            self.assertEqual(run.call_count, 1)


RUNS = '/api/projects/runs'
PREVIEW = '/api/projects/preview'


class ProjectHttpTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'tasks.db')
        self.app = Application(self.store, mode='real', runner=Mock(), project_runner=Mock())
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler(self.app))
        thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        thread.start()
        self.addCleanup(self.app.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        p = projects.catalog()[0]
        self.body = dict(project_id=p['id'], task_id=p['tasks'][0]['id'], request_id='a'*32)
        self.other = p['tasks'][1]['id']

    def request(self, path, body=None, headers=None):
        h = {'Content-Type': 'application/json', 'X-Task-Token': self.app.token, 'Origin': self.base}
        h.update(headers or {})
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        try:
            with urlopen(Request(self.base + path, data=data, headers=h), timeout=10) as r:
                return r.status, json.loads(r.read()), r.headers
        except HTTPError as e:
            return e.code, json.loads(e.read()), e.headers

    def test_catalog_visible_in_all_modes_but_execution_is_opt_in(self):
        for mode in ('demo', 'evidence', 'real'):
            app = Application(self.store, mode=mode)
            self.server.RequestHandlerClass = handler(app)
            status, page, _ = self.request('/api/projects')
            self.assertEqual((status, page['schema'], len(page['projects'])), (200, projects.VERSION, 5))
            self.assertFalse(page['enabled'])
            self.assertEqual(self.request(RUNS, self.body, {'X-Task-Token': app.token})[0], 403)
            self.assertEqual(self.request(RUNS)[0], 403)
        self.assertEqual(self.store.active_count(), 0)
        with self.assertRaises(ValueError):
            Application(self.store, mode='demo', project_runner=Mock())

    def test_missing_catalog_is_explicit_and_keeps_existing_routes(self):
        with patch('web.projects.catalog', side_effect=ValueError('private-path')):
            status, result, _ = self.request('/api/projects')
            self.assertEqual(status, 503)
            self.assertNotIn('private-path', str(result))
            self.assertIn(self.request(RUNS, self.body)[0], (400, 503))
            self.assertEqual(len(self.request('/api/info')[1]['cases']), 9)
            self.assertEqual(self.store.active_count(), 0)

    def test_project_archive_keeps_run_identity_and_never_enables_live_work(self):
        from web.project_archive import ProjectArchive
        jobs = []
        for p in projects.catalog():
            for t in p['tasks']:
                idx = len(jobs) + 1
                jobs.append(dict(case_id=t['id'], id=f'{idx:032x}', mode='project', status='failed',
                                 created=idx, updated=idx+1, cancel=0, result={'evidence': 'real-project'}))
        retry = dict(jobs[-1], id='c'*32)
        archive = ProjectArchive(jobs, [dict(job=retry, original=jobs[-1]['id'])])
        with self.assertRaises(ValueError):
            ProjectArchive(jobs, [dict(job=retry, original=jobs[0]['id'])])
        with self.assertRaises(ValueError):
            ProjectArchive(jobs[:-1] + jobs[:1])
        with self.assertRaises(ValueError):
            ProjectArchive(jobs[:-1] + [dict(jobs[-1], status='running')])
        with self.assertRaises(ValueError):
            Application(self.store, mode='real', archive=archive)
        saved = Application(self.store, mode='evidence', archive=archive)
        self.server.RequestHandlerClass = handler(saved)
        page = self.request('/api/projects')[1]
        self.assertFalse(page['enabled'])
        self.assertEqual(len(page['archive']), 30)
        self.assertEqual(page['archive'][jobs[-1]['case_id']]['id'], jobs[-1]['id'])
        self.assertEqual(page['archive'][jobs[-1]['case_id']]['recheck'], retry['id'])
        section = self.request(RUNS+'?limit=2&offset=1')[1]
        self.assertEqual(section['total'], 30)
        self.assertEqual([j['id'] for j in section['tasks']], [jobs[-2]['id'], jobs[-3]['id']])
        self.assertNotIn('result', section['tasks'][0])
        path = RUNS + '/' + jobs[-1]['id']
        self.assertEqual(self.request(path+'/download')[1], jobs[-1])
        self.assertEqual(self.request(RUNS+'/'+retry['id']+'/download')[1], retry)
        self.assertEqual(self.request('/api/tasks/'+jobs[-1]['id'])[0], 404)
        h = {'X-Task-Token': saved.token}
        self.assertEqual(self.request(RUNS, self.body, h)[0], 403)
        self.assertEqual(self.request(path+'/cancel', {}, h)[0], 403)
        self.assertEqual(self.store.active_count(), 0)
        self.assertEqual(self.store.list(), [])

    def test_missing_snapshot_does_not_disable_nine_case_history(self):
        from web.project_archive import load_archive
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertIsNone(load_archive(root))
            (root/'evidence').mkdir()
            (root/'evidence/p08d6-web-runs.json').write_text('{}')
            with self.assertRaises(ValueError):
                load_archive(root)

    def test_archive_requires_verifiable_results_even_with_matching_file_digest(self):
        import hashlib
        from web.project_archive import load_archive
        jobs = []
        for project in projects.catalog():
            for target in project['tasks']:
                key = len(jobs) + 1
                jobs.append(dict(job=dict(case_id=target['id'], id=f'{key:032x}', mode='project',
                                          status='succeeded', created=key, updated=key+1, cancel=0,
                                          result={'evidence': 'real-project'})))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'evidence/p08d6-web-runs.json'
            path.parent.mkdir()
            raw = json.dumps(dict(schema='p08d6-acceptance-v1', records=jobs, rechecks=[],
                                  summary={'verified': 30}, recheck_summary=None)).encode('utf-8')
            path.write_bytes(raw)
            path.with_suffix('.sha256').write_text(hashlib.sha256(raw).hexdigest(), encoding='ascii')
            with self.assertRaises(ValueError):
                load_archive(root)

    def test_submit_pagination_download_and_cancel_are_scoped_to_projects(self):
        self.assertTrue(self.request('/api/projects')[1]['enabled'])
        status, job, _ = self.request(RUNS, self.body)
        self.assertEqual((status, job['case_id'], job['mode']), (202, self.body['task_id'], 'project'))
        path = RUNS + '/' + job['id']
        legacy = self.app.submit({'case_id': self.app.cases[0]})
        self.assertEqual(self.request(RUNS + '?limit=1&offset=0')[1]['total'], 1)
        self.assertEqual(self.request('/api/tasks')[1]['total'], 1)
        self.assertEqual(self.request('/api/tasks/' + job['id'])[0], 404)
        self.assertEqual(self.request('/api/tasks/' + job['id'] + '/cancel', {})[0], 404)
        for end in ('', '/download', '/cancel'):
            self.assertEqual(self.request(RUNS + '/' + legacy['id'] + end, {} if end == '/cancel' else None)[0], 404)
        for query in ('?limit=101', '?limit=-1', '?offset=4&offset=8', '?offset='+'9'*40, '?x=y'):
            self.assertEqual(self.request(RUNS + query)[0], 400)
        self.assertEqual(self.request(path+'/cancel', {})[1]['status'], 'cancelled')
        status, saved, headers = self.request(path+'/download')
        self.assertEqual((status, saved), (200, self.request(path)[1]))
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(self.store.get(legacy['id'])['status'], 'queued')

    def test_live_summary_marks_container_interruption_without_exposing_results(self):
        job = self.app.submit_project(self.body)
        stage = dict(exit_code=125, failure_kind='environment', passed=0, failed=0, errors=0, skipped=0)
        result = dict(status='generation_execution_failed', stages=[stage], diagnosis='private details')
        self.store.finish(job['id'], result)
        ordinary = self.app.submit_project(dict(self.body, request_id='b'*32))
        self.store.finish(ordinary['id'], dict(status='failed', error='private details'))
        timeout = self.app.submit_project(dict(self.body, request_id='c'*32))
        self.store.finish(timeout['id'], dict(result, stages=[dict(stage, exit_code=124, failure_kind='timeout')]))
        rows = {r['id']: r for r in self.request(RUNS)[1]['tasks']}
        self.assertTrue(rows[job['id']].get('execution_interrupted'))
        self.assertTrue(rows[timeout['id']].get('execution_interrupted'))
        self.assertFalse(rows[ordinary['id']].get('execution_interrupted'))
        self.assertNotIn('private', json.dumps(rows))
        self.assertTrue(all('result' not in r and r['status']=='failed' for r in rows.values()))
        saved = self.request(RUNS+'/'+job['id']+'/download')[1]
        self.assertEqual(saved['result'], result)
        self.assertNotIn('execution_interrupted', saved)

    def test_only_exact_approved_pair_and_unique_fields_accepted(self):
        rejected = [None, [], 42, 'bad', {}, dict(self.body, task_id=self.app.cases[0]),
                    dict(self.body, task_id='unknown'), dict(self.body, task_id=['a']),
                    dict(self.body, project_id='other'), dict(self.body, project_id={}),
                    dict(self.body, url='https://invalid.example'), dict(self.body, path='../a.py'),
                    dict(self.body, model='new'), dict(self.body, request_id='-1'),
                    dict(self.body, request_id='\u00e9'*32), dict(self.body, request_id=True)]
        for bad in rejected:
            self.assertEqual(self.request(RUNS, json.dumps(bad).encode())[0], 400)
        self.assertEqual(self.request(RUNS, b'{"task_id":"a","task_id":"b"}')[0], 400)
        self.assertEqual(self.request(RUNS+'?cmd=x', self.body)[0], 400)
        self.assertEqual(self.request('/api/tasks', {'case_id': self.body['task_id']})[0], 400)
        self.assertEqual(self.store.active_count(), 0)

    def test_cross_site_access_rejected_before_processing(self):
        for headers in ({'Host': 'somewhere'}, {'Origin': 'null'}, {'Origin': 'https://example.org'},
                        {'X-Task-Token': 'bad'}):
            self.assertEqual(self.request(RUNS, self.body, headers)[0], 403)
            self.assertEqual(self.request(PREVIEW, b'bad', {'Content-Type': 'application/zip', **headers})[0], 403)
        self.assertEqual(self.store.active_count(), 0)

    def _local_post(self, path, media, raw):
        cls = self.server.RequestHandlerClass
        request = cls.__new__(cls)
        request.path, request.server = path, self.server
        request.connection, request.send = Mock(), Mock()
        request.rfile = BytesIO(raw)
        request.headers = HTTPMessage()
        for key, value in (('Host', self.base.removeprefix('http://')), ('Origin', self.base),
                           ('X-Task-Token', self.app.token), ('Content-Type', media),
                           ('Content-Length', str(len(raw)))):
            request.headers[key] = value
        return request

    def test_preview_rejects_invalid_headers_before_reading_upload(self):
        for key, new, code in [('Origin', None, 403), ('X-Task-Token', None, 403),
                               ('Content-Length', '4194305', 413), ('Content-Length', '1_024', 400),
                               ('Content-Type', 'application/json', 400), ('Transfer-Encoding', 'chunked', 400)]:
            with self.subTest(header=key, value=new), patch('web.server.preview.preview_zip') as parse:
                request = self._local_post(PREVIEW, 'application/zip', b'x' * 8192)
                del request.headers[key]
                if new:
                    request.headers[key] = new
                request.do_POST()
                self.assertEqual(request.send.call_args.args[0], code)
                self.assertEqual(request.rfile.tell(), 0)
                parse.assert_not_called()

    def test_duplicate_project_headers_cannot_create_work(self):
        for key in ('Host', 'Origin', 'X-Task-Token', 'Content-Type', 'Content-Length'):
            with self.subTest(header=key):
                request = self._local_post(RUNS, 'application/json', json.dumps(self.body).encode())
                request.headers[key] = request.headers[key]
                request.do_POST()
                self.assertIn(request.send.call_args.args[0], (400, 403))
        self.assertEqual(self.store.active_count(), 0)

    def test_rejected_upload_sends_error_before_bounded_discard(self):
        raw = b'x' * 150000
        request = self._local_post(PREVIEW, 'application/json', raw)
        del request.send
        request.send_response = Mock()
        request.send_header = Mock()
        request.end_headers = Mock()
        request.wfile = BytesIO()
        def after_response(how):
            self.assertEqual(how, socket.SHUT_WR)
            self.assertIn('error', json.loads(request.wfile.getvalue()))
            self.assertEqual(request.rfile.tell(), 0)
        request.connection.shutdown.side_effect = after_response
        request.rfile = Mock(wraps=request.rfile)
        with patch('web.server.preview.preview_zip') as parse:
            request.do_POST()
        request.send_response.assert_called_once_with(400)
        request.connection.shutdown.assert_called_once_with(socket.SHUT_WR)
        self.assertTrue(all(c.args[0] <= 65536 for c in request.rfile.read1.call_args_list))
        self.assertEqual(request.rfile.tell(), len(raw))
        parse.assert_not_called()

    def test_invalid_zip_content_type_returns_an_http_error_under_repetition(self):
        for _ in range(5):
            self.assertEqual(self.request(PREVIEW, b'x' * 120000)[0], 400)
        self.assertEqual(self.store.list(), [])

    def test_client_disconnect_after_submit_does_not_send_second_error_or_duplicate(self):
        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            with self.subTest(error=error):
                request = self._local_post(RUNS, 'application/json', json.dumps(self.body).encode())
                del request.send
                request.send_response = Mock()
                request.send_header = Mock()
                request.end_headers = Mock()
                request.wfile = Mock()
                request.wfile.write.side_effect = error('client closed the page')
                request.do_POST()
                request.send_response.assert_called_once_with(202)
                self.assertTrue(request.close_connection)
        self.assertEqual(self.store.active_count(), 1)
        self.assertEqual(self.request(RUNS, self.body)[1]['id'], self.store.list()[0]['id'])
        self.assertEqual(self.store.active_count(), 1)

    def test_busy_preview_rejects_without_buffering_and_releases_after_error(self):
        def upload():
            return self._local_post(PREVIEW, 'application/zip', b'not zip')
        with self.app.upload_slots, self.app.upload_slots:
            request = upload()
            request.do_POST()
            self.assertEqual(request.send.call_args.args[0], 429)
            self.assertEqual(request.rfile.tell(), 0)
        with patch('web.server.preview.preview_zip', side_effect=ValueError('bad data')):
            for _ in range(3):
                request = upload()
                request.do_POST()
                self.assertEqual(request.send.call_args.args[0], 400)

    def test_concurrent_submits_share_one_intent_across_restart(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(lambda _: self.request(RUNS, self.body), range(8)))
        self.assertEqual({v[0] for v in jobs}, {202})
        self.assertEqual(len({v[1]['id'] for v in jobs}), 1)
        self.assertEqual(self.store.active_count(), 1)
        self.assertEqual(self.request(RUNS, dict(self.body, task_id=self.other))[0], 409)
        recovered = Application(Store(self.store.path), mode='real', runner=Mock(), project_runner=Mock())
        same = recovered.submit_project(self.body)
        self.assertEqual(same['id'], jobs[0][1]['id'])
        self.assertEqual(same['status'], 'interrupted')
        self.assertEqual(self.store.active_count(), 0)

    def test_capacity_is_shared_and_duplicate_does_not_cost_an_extra_slot(self):
        first = self.request(RUNS, self.body)[1]['id']
        for case_id in self.app.cases:
            self.app.submit({'case_id': case_id})
        self.assertEqual(self.store.active_count(), 10)
        self.assertEqual(self.request(RUNS, self.body)[1]['id'], first)
        self.assertEqual(self.request(RUNS, dict(self.body, request_id='b'*32))[0], 429)
        self.app.close()
        self.assertNotEqual(self.request(RUNS, self.body)[0], 202)

    def test_serial_worker_cancellation_and_sanitized_failures(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(job, cancelled, *, progress):
            progress('generate')
            started.set()
            if not release.wait(5):
                raise RuntimeError('worker timeout')
            return {'status': 'cancelled' if cancelled() else 'verified'}
        self.app.project_runner.side_effect = [RuntimeError('private-error')]
        self.app.start()
        first = self.request(RUNS, self.body)[1]['id']
        def wait_done(key):
            for _ in range(120):
                saved = self.store.get(key)
                if saved['status'] not in ('running', 'queued'):
                    return saved
                time.sleep(.02)
            self.fail('worker did not finish')
        stopped = wait_done(first)
        self.assertEqual(stopped['status'], 'failed')
        self.assertNotIn('private-error', str(stopped))
        self.app.project_runner.side_effect = block
        self.app.runner.return_value = {'status': 'verified'}
        live = self.request(RUNS, dict(self.body, request_id='b'*32))[1]['id']
        self.assertTrue(started.wait(2))
        live_state = self.request(RUNS+'/'+live)[1]
        self.assertEqual(live_state['result']['stage'], 'generate')
        self.assertEqual(live_state['status'], 'running')
        queued = self.app.submit({'case_id': self.app.cases[0]})
        self.assertTrue(self.request(RUNS+'/'+live+'/cancel', {})[1]['cancel'])
        self.assertEqual(self.store.get(queued['id'])['status'], 'queued')
        release.set()
        self.assertEqual(wait_done(live)['status'], 'cancelled')
        self.assertEqual(wait_done(queued['id'])['status'], 'succeeded')
        self.assertEqual(self.app.runner.call_count, 1)
        self.assertEqual(self.app.project_runner.call_count, 2)

    def test_late_stage_reports_cannot_restore_finished_or_cancelled_rows(self):
        first = self.app.submit_project(self.body)
        self.assertEqual(self.store.claim(mode='project')['id'], first['id'])
        self.store.project_stage(first['id'], 'baseline')
        self.assertEqual(self.store.get(first['id'])['result'], {'stage': 'baseline'})
        self.store.cancel(first['id'])
        self.store.project_stage(first['id'], 'generate')
        self.assertEqual(self.store.get(first['id'])['result'], {'stage': 'baseline'})
        self.store.finish(first['id'], {'status': 'cancelled'})
        self.store.project_stage(first['id'], 'generate')
        self.assertEqual(self.store.get(first['id'])['result'], {'status': 'cancelled'})

    def test_zip_is_a_separate_stateless_route_without_command_or_task_data(self):
        from tests.test_web_preview import archive
        raw = archive([('module.py', '# padding\n'*800 + 'def go(): pass')])
        h = {'Content-Type': 'application/zip'}
        status, page, _ = self.request(PREVIEW, raw, h)
        self.assertEqual(status, 200)
        self.assertEqual(page['modules'][0]['functions'][0]['name'], 'go')
        self.assertEqual(self.request(PREVIEW, b'not a zip', h)[0], 400)
        self.assertEqual(self.request(PREVIEW, raw)[0], 400)
        self.assertEqual(self.request(RUNS, b'{}', h)[0], 400)
        self.assertEqual(self.request(PREVIEW+'?run=true', raw, h)[0], 400)
        self.assertEqual(self.store.list(), [])
        self.app.project_runner.assert_not_called()
