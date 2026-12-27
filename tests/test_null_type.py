"""The controlled null/type suite must use the ordinary workflow's safety gates."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agents import generator, repairer
from execution.docker_runner import ExecutionResult
from models.adapter import Completion
from workflow import orchestrator
from workflow.state import Failure, FailureKind, Policy, RepairInput, Repository, TestRun


class NullTypeTests(unittest.TestCase):
    def preview(self, *args):
        output = io.StringIO()
        with patch('sys.argv', ['workflow.orchestrator', *args]), contextlib.redirect_stdout(output), \
                patch.object(orchestrator, 'run_case') as run, patch.object(orchestrator, 'ModelClient') as model:
            self.assertEqual(orchestrator.main(), 0)
            model.assert_not_called()
            run.assert_not_called()
        return json.loads(output.getvalue())

    def test_preview_separates_controlled_suites_and_selects_one(self):
        boundary = self.preview()
        self.assertEqual(boundary['cases'], ['age_threshold', 'take_first', 'sum_inclusive'])
        new = self.preview('--suite', 'null_type')
        self.assertEqual(new['cases'], ['pilot_null_type', 'null_preserve_falsy', 'null_strict_count'])
        self.assertNotEqual(new['fixture_manifest'], boundary['fixture_manifest'])
        single = self.preview('--suite', 'null_type', '--case', 'null_strict_count')
        self.assertEqual(single['cases'], ['null_strict_count'])
        self.assertEqual(new['fixture_manifest'], single['fixture_manifest'])

    def test_cannot_start_cross_suite_or_unknown_case(self):
        for args in (['--case', 'null_strict_count'], ['--suite', 'null_type', '--case', 'age_threshold'],
                     ['--suite', 'null_type', '--case', 'pilot_exception']):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.preview(*args)

    def test_incomplete_or_changed_replay_never_starts_or_rewrites_history(self):
        preview = self.preview('--suite', 'null_type')
        case_id = preview['cases'][0]
        base = {'fixture_manifest': preview['fixture_manifest'], 'image_id': 'fixed', 'schema': 1,
                'suite': 'null_type', 'cases': [{'case_id': case_id, 'status': 'verified'}]}
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'saved.json'
            args = ['orchestrator', '--suite', 'null_type', '--case', case_id,
                    '--image-id', 'fixed', '--artifacts', folder, '--replay', str(report)]
            for change in ({'cases': []}, {'cases': base['cases'] * 2}, {'fixture_manifest': {}},
                           {'image_id': 'different'}, {}):
                with self.subTest(change=change), patch('sys.argv', args), \
                        patch.object(orchestrator, 'run_case') as execute:
                    before = json.dumps(dict(base, **change))
                    report.write_text(before, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        orchestrator.main()
                    execute.assert_not_called()
                    self.assertEqual(report.read_text(encoding='utf-8'), before)
            with patch('sys.argv', args + ['--export', str(report)]), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                orchestrator.main()

    def test_null_run_will_not_overwrite_an_existing_export_or_contact_model(self):
        with tempfile.TemporaryDirectory() as folder:
            export = Path(folder) / 'saved.json'
            export.write_text('prior result', encoding='utf-8')
            args = ['orchestrator', '--suite', 'null_type', '--image-id', 'fixed',
                    '--artifacts', folder, '--call', '--export', str(export)]
            with patch('sys.argv', args), patch.object(orchestrator, 'Config') as config, \
                    patch.object(orchestrator, 'ModelClient') as model, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                orchestrator.main()
            config.from_env.assert_not_called()
            model.assert_not_called()
            self.assertEqual(export.read_text(encoding='utf-8'), 'prior result')

    def test_latest_summary_is_reserved_before_live_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            args = ['orchestrator', '--suite', 'null_type', '--image-id', 'fixed', '--artifacts', folder,
                    '--call', '--export', str(Path(folder) / 'latest-summary.json')]
            with patch('sys.argv', args), patch.object(orchestrator, 'Config') as config, \
                    patch.object(orchestrator, 'ModelClient'), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                orchestrator.main()
            config.from_env.assert_not_called()

    def test_replay_records_must_include_complete_generation_before_starting(self):
        from types import SimpleNamespace
        for suite, path, loader in (
            ('null_type', 'p08c2-null-type.json', orchestrator.load_null_type_cases),
            ('boundary', 'p06-real-workflow.json', orchestrator.load_cases),
        ):
            data = json.loads((orchestrator.PROJECT_ROOT / 'evidence' / path).read_bytes())
            args = SimpleNamespace(suite=suite, image_id=data.get('image_id'), feedback=suite == 'boundary')
            cases, _, manifest = loader()
            rows = orchestrator._replay_cases(data, manifest, cases, args)
            self.assertEqual(set(rows), {c['id'] for c in cases})
            target = data['feedback_child'] if args.feedback else data['cases'][0]
            for obj, field in ((target['generation'], 'rationale'), (target['generation']['files'][0], 'path'),
                               (target['generation']['files'][0], 'content')):
                original = obj.pop(field)
                with self.subTest(suite=suite, field=field), self.assertRaises(ValueError):
                    orchestrator._replay_cases(data, manifest, cases, args)
                obj[field] = original

    def test_new_suite_has_disjoint_private_tests_and_no_solution_in_visible_inputs(self):
        cases, validation, manifest = orchestrator.load_null_type_cases()
        self.assertEqual(set(validation), {c['id'] for c in cases})
        self.assertEqual(len(cases), 3)
        for c in cases:
            self.assertEqual(c['defect_type'], 'null_type')
            self.assertEqual(set(c), {'id', 'defect_type', 'requirements', 'sources', 'original_tests'})
            v = validation[c['id']]
            self.assertNotEqual(c['sources'], v['reference_sources'])
            self.assertTrue(v['holdout_tests'])
            self.assertTrue(set(v['holdout_tests']).isdisjoint(c['original_tests']))
        self.assertTrue(manifest)
        # The legacy pilot accepts strings, including subclasses. A fix based on
        # type(x) is str must be rejected even when generated tests omit this.
        self.assertIn('tests/test_string_subclass.py', validation['pilot_null_type']['holdout_tests'])

    def test_dispatch_uses_case_type_and_stops_on_unhandled_type_error(self):
        case = {'id': 'unseen_input', 'defect_type': 'null_type',
                'requirements': ['Keep zero. None returns 7.'],
                'sources': {'app.py': 'def f(x): return x or 7\n'},
                'original_tests': {'test_old.py': 'from app import f\ndef test_old(): assert f(1)==1\n'}}
        private = {'reference_sources': {'app.py': 'def f(x): return 7 if x is None else x\n'},
                   'holdout_tests': {'test_secret.py': 'def test_secret(): assert 1\n'}}
        sent = []

        def complete(messages):
            sent.append(messages)
            req = json.loads(messages[1]['content'])
            return Completion(json.dumps({'task_id': req['task_id'], 'base_revision': req['base_revision'],
                'rationale': 'Zero must survive.', 'files': [{'path': 'tests/generated/test_zero.py',
                'content': 'from app import f\ndef test_zero(): assert f(0)==0\n'}]}), 'unit-test', None)

        class Client:
            pass

        client = Client()
        client.complete = complete
        for kind in ('null_type', 'boundary'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                ok = ExecutionResult(TestRun('ok', 'hash', 0, 1, 0, 0), folder, True)
                bad = ExecutionResult(TestRun('bad', 'hash', 1, 0, 1, 0,
                    failure=Failure(FailureKind.ENVIRONMENT, 'TypeError')), folder, True)
                with patch.object(orchestrator, 'run_tests', side_effect=[ok, ok, bad]), \
                        patch.object(orchestrator, 'run_repair_session') as repair:
                    result = orchestrator.run_case(dict(case, defect_type=kind), private,
                        client=client, image_id='unused', artifact_root=Path(folder))
                self.assertEqual(result['status'], 'generation_execution_failed')
                repair.assert_not_called()
                prompt, data = sent[-1]
                self.assertNotIn('test_secret', data['content'])
                self.assertNotIn('if x is None', data['content'])
                if kind == 'null_type':
                    self.assertIn('None', prompt['content'])
                    self.assertIn('pytest.raises(TypeError)', prompt['content'])
                    self.assertIn('object()', prompt['content'])
                    self.assertIn('subclasses', prompt['content'])
                    self.assertNotEqual(result['generation_prompt_version'], generator.PROMPT_VERSION)
                else:
                    self.assertEqual(prompt['content'], generator.SYSTEM)

    def test_repair_message_bound_to_latest_failed_source_and_strict_type_contract(self):
        from agents.null_type import NullTypeRepairer
        source = 'def count(value): return value\n'
        tests = (('test_count.py', 'def test_count(): assert count(1) == 1\n'),)
        repo = Repository('p', 'rev', ('app.py',), ('test_count.py',))
        ctx = repairer.RepairContext(('Accept only built-in int, not bool.',),
            (('app.py', hashlib.sha256(source.encode()).hexdigest()),), tests)
        sources = (('app.py', source),)
        failed = TestRun('latest', repairer.context_digest(sources, tests), 1, 0, 1, 0,
                         failure=Failure(FailureKind.TEST_ASSERTION, 'expected TypeError'))
        req = RepairInput('t', repo, Policy(), failed, 1, sources, 'DID NOT RAISE')
        seen = []

        class Client:
            def complete(self, messages):
                seen.extend(messages)
                return Completion(json.dumps({'task_id': 't', 'base_revision': 'rev', 'based_on_run_id': 'latest',
                    'diagnosis': 'app.py:1 accepts bool', 'files': [{'path': 'test_count.py',
                    'content': 'def test_count(): assert True\n'}]}), 'unit-test', None)

        agent = NullTypeRepairer(Client(), ctx, failure_evidence=(
            ('suite', 'test_case', "Failed: DID NOT RAISE <class 'TypeError'>", ''),))
        output = agent.repair(req)
        self.assertEqual(output.failure.kind, FailureKind.INVALID_OUTPUT)
        self.assertNotEqual(agent.prompt_version, repairer.PROMPT_VERSION)
        self.assertIn('bool', seen[0]['content'])
        self.assertIn('missing or overly permissive input guard', seen[0]['content'])
        self.assertNotIn('boundary defects', seen[0]['content'])
        payload = json.loads(seen[1]['content'])
        self.assertEqual(payload['based_on_run_id'], 'latest')
        self.assertEqual(payload['requirements'], list(ctx.requirements))
        self.assertEqual(payload['sources'][0]['content'], source)
        self.assertNotIn('holdout', payload)


if __name__ == '__main__':
    unittest.main()
