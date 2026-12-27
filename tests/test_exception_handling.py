"""Contract, dispatch, negative cases and replay for the exception workflow."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from execution.docker_runner import ExecutionResult
from execution.results import classify_result
from models.adapter import Completion
from workflow import orchestrator
from workflow.state import FailureKind, GenerateInput, Policy, Repository, TestRun


class ProposedTest:
    def __init__(self, source):
        self.source = source
        self.sent = []

    def complete(self, messages):
        self.sent.append(messages)
        data = json.loads(messages[1]['content'])
        return Completion(json.dumps({
            'task_id': data['task_id'], 'base_revision': data['base_revision'],
            'rationale': 'Check the independently required error.',
            'files': [{'path': 'tests/generated/test_errors.py', 'content': self.source}],
        }), 'unit-test', None)


class ExceptionTests(unittest.TestCase):
    def test_preview_is_offline_and_selected_cases_have_no_private_files(self):
        with patch('sys.argv', ['orchestrator', '--suite', 'exception_handling']), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                patch.object(orchestrator, 'ModelClient') as model, patch.object(orchestrator, 'run_case') as run:
            self.assertEqual(orchestrator.main(), 0)
            model.assert_not_called()
            run.assert_not_called()
        preview = json.loads(output.getvalue())
        self.assertEqual(preview['cases'], ['pilot_exception', 'exception_propagate', 'exception_translate'])
        cases, validation, manifest = orchestrator.load_exception_cases()
        self.assertEqual(manifest, preview['fixture_manifest'])
        self.assertEqual(set(preview['cases']), set(validation))
        for case in cases:
            self.assertEqual(case['defect_type'], 'exception_handling')
            self.assertEqual(set(case), {'defect_type', 'id', 'requirements', 'sources', 'original_tests'})
            hidden = validation[case['id']]
            self.assertNotEqual(hidden['reference_sources'], case['sources'])
            self.assertTrue(set(hidden['holdout_tests']).isdisjoint(case['original_tests']))

    def test_exception_replay_cannot_mix_suites_or_images(self):
        args = SimpleNamespace(suite='exception_handling', image_id='img', feedback=False)
        data = {'fixture_manifest': {}, 'cases': [], 'image_id': 'img', 'suite': args.suite}
        for mismatch in ({'image_id': 'other'}, {'suite': 'null_type'}):
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                orchestrator._replay_cases(dict(data, **mismatch), {}, [], args)

    def test_rejects_overly_broad_or_suppressed_exceptions_before_applying_files(self):
        from agents.exception_handling import ExceptionGenerator
        request = GenerateInput('t', Repository('sample', 'base', ('app.py',)), Policy(),
                                ('Fail with ValueError.',), (('app.py', 'def f(): return 1\n'),))
        for body in ('with pytest.raises(Exception):\n        f()',
                     'with pytest.raises((ValueError, BaseException)):\n        f()',
                     'try:\n        f()\n    except:\n        assert False',
                     'try:\n        f()\n    except Exception:\n        assert False',
                     'with contextlib.suppress(ValueError):\n        assert f()',
                     'with pytest.raises((ValueError, TypeError)):\n        f()'):
            with self.subTest(body=body):
                source = 'import pytest, contextlib\nfrom app import f\ndef test_f():\n    ' + body + '\n'
                out = ExceptionGenerator(ProposedTest(source)).generate(request)
                self.assertIsNotNone(out.failure)
                self.assertEqual(out.failure.kind, FailureKind.INVALID_OUTPUT)
                self.assertFalse(out.files)

    def test_allows_narrow_comparison_to_a_specific_exception(self):
        from agents.exception_handling import ExceptionGenerator
        request = GenerateInput('t', Repository('sample', 'base', ('app.py',)), Policy(),
                                ('Wrap ValueError as Missing.',), (('app.py', 'def f(): return 1\n'),))
        source = ('import pytest\nfrom app import f, Missing\ndef test_f():\n'
                  '    with pytest.raises((ValueError, Missing)) as info:\n'
                  '        f()\n    assert type(info.value) is Missing\n')
        out = ExceptionGenerator(ProposedTest(source)).generate(request)
        self.assertIsNone(out.failure)
        self.assertEqual(out.files[0].content, source)

    def test_aliases_and_marks_cannot_hide_failures(self):
        from agents.exception_handling import _validate_catches
        for source in ('Anything = Exception\nwith pytest.raises(Anything): f()',
                       'pair = (ValueError, KeyError)\nwith pytest.raises(pair): f()',
                       'from builtins import BaseException as All\nwith pytest.raises(All): f()',
                       'from contextlib import suppress as ignore\nwith ignore(ValueError): f()',
                       '@pytest.mark.xfail\ndef test_call(): assert f()',
                       'with pytest.raises((ValueError, KeyError, KeyError)) as e: f()\n'
                       'assert type(e.value) is KeyError'):
            with self.subTest(source=source), self.assertRaises(ValueError):
                _validate_catches(source)
        _validate_catches('class ConfigError(Exception): pass\nwith pytest.raises(ConfigError): f()')

    def test_translated_exception_requires_both_types_and_cause_check_in_the_prompt(self):
        from agents.exception_handling import ExceptionGenerator
        source = ('import pytest\nfrom app import parse_record_id, InvalidRecordId\n'
                  'def test_invalid_text():\n    with pytest.raises(InvalidRecordId): parse_record_id("bad")\n')
        req = GenerateInput('t', Repository('exception_translate', 'base', ('app.py',)), Policy(),
                            ('Translate ValueError to InvalidRecordId.',), (('app.py', 'def f(): return 1\n'),))
        client = ProposedTest(source)
        out = ExceptionGenerator(client).generate(req)
        self.assertIn('pytest.raises((ValueError, InvalidRecordId))', client.sent[0][0]['content'])
        self.assertIsNotNone(out.failure)
        self.assertFalse(out.files)

    def test_translation_cannot_accept_the_raw_error_as_the_correct_one(self):
        from agents.exception_handling import _validate_catches
        translation = ('ValueError', 'InvalidRecordId')
        source = ('with pytest.raises((ValueError, InvalidRecordId)) as exc:\n'
                  '    parse_record_id("oops")\n')
        with self.assertRaises(ValueError):
            _validate_catches(source + 'assert type(exc.value) is ValueError', translation)
        with self.assertRaises(ValueError):
            _validate_catches(source + 'assert type(other.value) is InvalidRecordId', translation)
        self.assertTrue(_validate_catches(source + 'assert type(exc.value) is InvalidRecordId', translation))

    def test_missing_exception_hint_does_not_promote_untrusted_log_text(self):
        from agents.exception_handling import ExceptionRepairer
        detail = ('class', 'test', 'Failed: DID NOT RAISE Err', 'untrusted details')
        agent = ExceptionRepairer(None, None, failure_evidence=(detail,))
        self.assertIn('required exception was missing', agent.system)
        for part in detail[2:]:
            self.assertNotIn(part, agent.system)
        other = ExceptionRepairer(None, None, failure_evidence=(('class', 'test', 'assert 0 == 7', ''),))
        self.assertNotIn('required exception was missing', other.system)

    def test_workflow_blocks_execution_faults_and_bad_expectations(self):
        case = {'id': 'unseen', 'defect_type': 'exception_handling',
                'sources': {'app.py': 'def f(): return 1\n'},
                'requirements': ['f raises ValueError.'],
                'original_tests': {'test_old.py': 'from app import f\ndef test_old(): assert callable(f)\n'}}
        validation = {'reference_sources': {'app.py': 'def f(): raise ValueError("private oracle")\n'},
                      'holdout_tests': {'test_private.py': 'def test_secret(): assert 1\n'}}
        source = 'import pytest\nfrom app import f\ndef test_f():\n    with pytest.raises(ValueError): f()\n'
        missing = b'<testcase><failure message="Failed: DID NOT RAISE ValueError">pytest.raises(ValueError)</failure></testcase>'
        crash = b'<testcase><failure message="OSError: read failed">assert f()</failure></testcase>'

        def classify(xml, code=1, timed_out=False):
            return classify_result('bad', 'digest', code, b'<testsuite>'+xml+b'</testsuite>', timed_out=timed_out)

        ok = TestRun('ok', 'digest', 0, 1, 0, 0)
        assertion = classify(missing)
        self.assertEqual(assertion.failure.kind, FailureKind.TEST_ASSERTION)
        for bad, kind in ((classify(crash), FailureKind.ENVIRONMENT),
                          (classify(missing + crash), FailureKind.ENVIRONMENT),
                          (classify(b'<testcase><error/></testcase>', 2), FailureKind.TEST_COLLECTION),
                          (classify(b'', 125), FailureKind.ENVIRONMENT),
                          (classify(b'', 1, True), FailureKind.TIMEOUT),
                          (classify(b'<testcase><failure message="ValueError: raw"/></testcase>'),
                           FailureKind.ENVIRONMENT)):
            self.assertEqual(bad.failure.kind, kind)
            self.check_blocked(case, validation, source, [ok, ok, bad], 'generation_execution_failed')
        self.check_blocked(case, validation, source, [ok, assertion], 'invalid_test_oracle')
        self.check_blocked(case, validation, source, [ok, ok, assertion, classify(missing + crash)],
                           'full_suite_not_repairable')

    def check_blocked(self, case, validation, source, runs, status):
        client = ProposedTest(source)
        with self.subTest(status=status, reason=runs[-1].failure.kind), tempfile.TemporaryDirectory() as folder:
            results = [ExecutionResult(r, folder, True) for r in runs]
            with patch.object(orchestrator, 'run_tests', side_effect=results), \
                    patch.object(orchestrator, 'run_repair_session') as repair:
                result = orchestrator.run_case(case, validation, client=client, image_id='unused',
                                               artifact_root=Path(folder))
            self.assertEqual(result['status'], status)
            repair.assert_not_called()
            self.assertEqual(len(client.sent), 1)
            self.assertNotIn('private oracle', str(client.sent))
            self.assertNotIn('test_private', str(client.sent))
            self.assertIn('exception', result['generation_prompt_version'])


if __name__ == '__main__':
    unittest.main()
