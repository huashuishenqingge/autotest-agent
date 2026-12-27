"""P08C-5: one reviewed inventory for the UI, workflow, demo and saved results."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from web import server
from workflow.case_catalog import SUITES, PUBLISHED, ROOT, read_record


class WebCaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Match run_case's canonical artifact root, even under a redirected TEMP.
        self.root = Path(temp.name).resolve()
        self.store = server.Store(self.root / 'tasks.sqlite3')
        self.catalog = read_record(PUBLISHED)['cases']

    def test_public_metadata_for_every_mode_is_ordered_and_allowlisted(self):
        public = {'case_id', 'suite', 'category', 'title', 'function', 'example', 'observed', 'expected'}
        for mode in ('demo', 'real', 'evidence'):
            app = server.Application(self.store, mode=mode)
            self.assertEqual(app.cases, [r['case_id'] for r in self.catalog])
            for visible, row in zip(app.case_catalog, self.catalog, strict=True):
                self.assertEqual(set(visible), public | {'guide', 'task_id'})
                self.assertEqual({k: visible[k] for k in public}, {k: row[k] for k in public})
                self.assertEqual(set(visible['guide']), {'testing', 'repair'})
                if mode == 'evidence':
                    self.assertEqual(visible['task_id'], row['task_id'])

    def test_only_nine_ids_accepted_and_history_cannot_submit(self):
        app = server.Application(self.store)
        for body in ({'case_id': 'age_threshold-coverage-child'}, {'case_id': 'pilot_boundary'},
                     {'case_id': 'exception_translate', 'suite': 'boundary'},
                     {'case_id': ['age_threshold']}, {'case_id': '../validation'}):
            with self.assertRaises(ValueError):
                app.submit(body)
        history = server.Application(self.store, mode='evidence')
        for r in self.catalog:
            request = {'case_id': r['case_id']}
            self.assertEqual(app.submit(request)['case_id'], r['case_id'])
            with self.assertRaises(ValueError):
                history.submit(request)
        self.assertEqual(self.store.active_count(), 9)

    def test_real_worker_cannot_fall_back_to_demo(self):
        app = server.Application(self.store, mode='real')
        self.addCleanup(app.close)
        with self.assertRaises(ValueError):
            app.start()

    def test_demo_shows_only_selected_tests_and_patch_without_execution(self):
        with patch('web.server.time.sleep'), patch('models.adapter.ModelClient') as model, \
                patch('workflow.orchestrator.run_case') as run:
            for r in self.catalog:
                task = {'case_id': r['case_id']}
                result = server.demo_runner(task, lambda: False)
                self.assertEqual(result['evidence'], 'simulated')
                self.assertIsNone(result['coverage'])
                self.assertNotIn('workflow', result)
                self.assertIn(r['function'], result['diagnosis'])
                self.assertIn(r['function'], result['tests'])
                self.assertIn('模拟', result['diagnosis'])
                saved = read_record(ROOT / r['sources']['evidence'])
                row = next(c for c in saved['cases'] if c['case_id'] == r['case_id'])
                self.assertEqual(result['diff'], row['repair']['attempts'][0]['patch_diff'])
                self.assertEqual(result['tests'], '\n'.join(f['content'] for f in row['generation']['files']))
                self.assertEqual(server.demo_runner(task, lambda: True)['status'], 'cancelled')
            model.assert_not_called()
            run.assert_not_called()

    def test_real_runner_routes_each_case_to_matching_visible_and_private_inputs(self):
        with patch('models.adapter.Config.from_env'), patch('models.adapter.ModelClient') as model, \
                patch('workflow.orchestrator.run_case', return_value={'status': 'verified'}) as run:
            model.return_value.config.model = 'approved'
            model.return_value.list_models.return_value = ['approved']
            runner = server.real_runner('sha256:' + 'a'*64, self.root)
            for suite, (_, loader, *_) in SUITES.items():
                cases, validation, _ = loader()
                for case in cases:
                    key = case['id']
                    result = runner({'case_id': key}, lambda: False)
                    self.assertEqual(result['evidence'], 'real')
                    visible, private = run.call_args.args
                    self.assertEqual(visible, dict(case, require_coverage=suite != 'boundary'))
                    self.assertEqual(private, validation[key])
                    self.assertFalse(set(visible) & {'holdout_tests', 'reference_sources'})
            self.assertEqual(run.call_count, 9)
            self.assertEqual(model.return_value.ensure_safe.call_count, 9)

    def test_live_parent_and_child_never_publish_evaluator_tracebacks(self):
        def stage(name, message):
            directory = self.root / name
            directory.mkdir()
            (directory / 'log.txt').write_text(message, encoding='utf-8')
            return {'artifact_directory': str(directory), 'run': {'passed': 2}}
        parent = {'status': 'verified', 'baseline': stage('before', 'visible log'),
                  'reference': stage('oracle', 'private reference'),
                  'repair': {'independent_validation': stage('holdout', 'private tests')}}
        child = {'status': 'failed', 'independent_validation': stage('child', 'private child'),
                 'generation_candidate': stage('untrusted', 'private data')}
        with patch('models.adapter.Config.from_env'), patch('models.adapter.ModelClient') as model, \
                patch('workflow.orchestrator.run_case', side_effect=[parent, child]), \
                patch('workflow.orchestrator.feedback_case'):
            model.return_value.config.model = 'approved'
            model.return_value.list_models.return_value = ['approved']
            result = server.real_runner('sha256:' + 'a'*64, self.root, feedback=True)(
                {'case_id': 'exception_propagate'}, lambda: False)
        self.assertIn('visible log', json.dumps(result))
        self.assertNotIn('private', json.dumps(result))
        self.assertNotIn('artifact_directory', json.dumps(result))
        self.assertEqual(result['feedback_child']['independent_validation']['run']['passed'], 2)

    def test_history_binds_nine_parents_to_their_own_final_bundle(self):
        server.import_saved_evidence(self.store)
        self.assertEqual(self.store.summaries()['total'], 10)
        for r in self.catalog:
            task = self.store.get(r['task_id'])
            self.assertEqual((task['case_id'], task['mode']), (r['case_id'], 'evidence'))
            result = task['result']
            saved = result['workflow']
            bundle = (ROOT / r['sources']['evidence']).read_bytes()
            self.assertEqual(result['bundle_sha256'], hashlib.sha256(bundle).hexdigest())
            self.assertEqual(result['evidence'], 'saved-real')
            self.assertIn('历史', result['notice'])
            self.assertEqual(saved['case_id'], r['case_id'])
            self.assertEqual(saved['repair']['independent_validation']['run']['passed'], r['counts']['final'])
            self.assertNotIn('artifact_directory', json.dumps(result))
            self.assertNotIn('holdout_tests', json.dumps(result))

    def test_last_suite_cannot_publish_a_mismatched_parent_or_partial_import(self):
        path = ROOT / 'evidence/p08c3-exception.json'
        saved = read_record(path)
        saved['cases'][2]['task_id'] = 'a'*32
        original = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda p: json.dumps(saved).encode() if p == path else original(p)):
            with self.assertRaises(ValueError):
                server.import_saved_evidence(self.store)
        self.assertEqual(self.store.list(), [])
