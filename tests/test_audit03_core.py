"""Regression cases from AUDIT-03, independent of historical run artifacts."""
from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from agents.generator import Generator
from execution.results import classify_result
from experiments.context import ScopedGenerator, build_messages
from models.adapter import Completion
from tests import test_repair_session
from workflow.state import FailureKind, GenerateInput, Policy, Repository


class ClassificationTests(unittest.TestCase):
    @staticmethod
    def classify(*failures):
        suite = ET.Element('testsuite')
        for attributes, text in failures:
            case = ET.SubElement(suite, 'testcase', name='test_flush')
            ET.SubElement(case, 'failure', attributes).text = text
        return classify_result('run', 'digest', 1, ET.tostring(suite)).failure.kind

    def test_invocation_exceptions_are_independent_of_assertion_source(self):
        for line in ('wrapper.flush()', 'assert wrapper.flush() is None'):
            for error in ('BrokenPipeError', 'TypeError', 'IndexError'):
                with self.subTest(line=line, error=error):
                    message = error + ': broken pipe'
                    self.assertEqual(self.classify(({'message': message}, line + '\n' + message)),
                                     FailureKind.ENVIRONMENT)

    def test_only_authoritative_assertion_evidence_enters_repair(self):
        valid = [
            ({'type': 'builtins.AssertionError', 'message': 'custom'}, ''),
            ({'message': 'assert 1 == 2'}, 'assert 1 == 2'),
            ({'message': 'AssertionError: requirement'}, ''),
            ({'message': 'Failed: DID NOT RAISE ValueError'}, 'with pytest.raises(ValueError):'),
        ]
        self.assertEqual(self.classify(*valid), FailureKind.TEST_ASSERTION)
        for invalid in [
            ({'message': 'RuntimeError: assert a == b'}, 'AssertionError mentioned in source'),
            ({'message': 'AssertionErrorWrapper: bad'}, ''),
            ({'type': 'TypeError', 'message': 'assert something'}, 'assert something'),
            ({'type': 'ValueError', 'message': 'Failed: DID NOT RAISE ValueError'}, 'pytest.raises'),
            ({'message': 'Failed: DID NOT RAISE ValueError'}, 'pytest.fail()'),
            ({}, 'assert something'),
        ]:
            with self.subTest(invalid=invalid):
                self.assertEqual(self.classify(valid[0], invalid), FailureKind.ENVIRONMENT)

    def test_success_on_repeat_stops_repair_and_preserves_both_runs(self):
        fixture = test_repair_session.SessionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def execute(*args, **kwargs):
            result = fixture.runner(*args, **kwargs)
            if fixture.sequence != 3:
                return result
            (Path(result.artifact_directory) / 'junit.xml').write_text(
                '<testsuite><testcase name="old"/><testcase name="new"/></testsuite>')
            return replace(result, run=replace(result.run, exit_code=0, passed=2, failed=0, failure=None))

        with patch('repair.session.run_tests', side_effect=execute):
            record = fixture.run_session(fixture.client())
        self.assertEqual(record['status'], 'not_reproducible')
        self.assertEqual(record['initial_failure']['run']['failed'], 1)
        self.assertEqual(record['reproduction']['run']['passed'], 2)
        self.assertEqual(record['attempts'], [])
        self.assertEqual(fixture.calls, [])


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.path = 'src/z.py'
        repo = Repository('p', 'rev', (self.path,), ('tests/generated/test_prev.py',))
        source = '\n' * 499 + 'def f(x):\n    if x:\n        return True\n    return False\n'
        self.request = GenerateInput('t', repo, Policy(), ('f(1) is true',), ((self.path, source),))
        self.target = (self.path, 'f')
        self.file = {'path': 'tests/generated/test_new.py', 'content': 'def test_f(): assert f(1)'}
        self.valid = {'task_id': 't', 'base_revision': 'rev', 'rationale': 'check f', 'files': [self.file]}

    def test_target_function_gaps_survive_truncation_of_files_and_lines(self):
        files = {'src/a.py': {'missing_lines': list(range(1, 3000))},
                 self.path: {'missing_lines': list(range(1, 502)),
                             'missing_branches': [[n, n + 1] for n in range(1, 500)] + [[501, -500]]}}
        original = json.dumps(files)
        messages, audit = build_messages(self.request, self.request.requirements, self.target, (), 'system',
                                         coverage_hint={'files': files})
        hint = json.loads(messages[1]['content'])['coverage_hint']
        self.assertTrue(hint['truncated'])
        self.assertLessEqual(len(json.dumps(hint, ensure_ascii=False)), 1500)
        self.assertLessEqual(audit['characters'], 16000)
        self.assertEqual(list(hint['files'])[0], self.path)
        self.assertIn(501, hint['files'][self.path]['missing_lines'])
        self.assertIn([501, -500], hint['files'][self.path]['missing_branches'])
        self.assertEqual(json.dumps(files), original)

    def test_full_target_file_stays_visible_and_small_hint_is_lossless(self):
        files = {'earlier.py': {'missing_lines': [14], 'missing_branches': []},
                 self.path: {'missing_lines': [], 'missing_branches': []}}
        messages, _ = build_messages(self.request, self.request.requirements, self.target, (), 'system',
                                     coverage_hint={'files': files})
        hint = json.loads(messages[1]['content'])['coverage_hint']
        self.assertEqual(hint, {'files': files, 'truncated': False})
        self.assertEqual(next(iter(hint['files'])), self.path)

    def test_invalid_replies_have_safe_distinct_reasons_and_no_retry(self):
        bad = [
            ('not-json-private', 'invalid_json'),
            (json.dumps({'files': [], 'private': 123}), 'missing_fields'),
            (json.dumps(dict(self.valid, private='private')), 'unexpected_fields'),
            (json.dumps(dict(self.valid, files=[dict(self.file, path='tests/generated/TEST_prev.py')])), 'existing_file'),
            (json.dumps(dict(self.valid, files=[self.file, self.file])), 'duplicate_file'),
            (json.dumps(dict(self.valid, files=[dict(self.file, content='def private(')])), 'invalid_syntax'),
            (json.dumps(dict(self.valid, files=[dict(self.file, content='def test_private(): pass')])), 'missing_assertion'),
            (json.dumps(dict(self.valid, task_id='private')), 'stale_identity'),
        ]
        for constructor in (Generator, lambda client: ScopedGenerator(client, self.target, ())):
            for content, expected in bad:
                with self.subTest(generator=constructor, cause=expected):
                    client = Mock()
                    client.complete.return_value = Completion(content, 'fake', None)
                    result = constructor(client).generate(self.request)
                    self.assertEqual(result.files, ())
                    self.assertEqual(result.failure.kind, FailureKind.INVALID_OUTPUT)
                    self.assertIn(expected, result.failure.message)
                    self.assertNotIn('private', result.failure.message)
                    client.complete.assert_called_once()

    def test_second_invalid_reply_does_not_reuse_previous_candidate_or_context(self):
        client = Mock()
        client.complete.side_effect = [Completion(json.dumps(self.valid), 'fake', None),
                                       Completion('{', 'fake', None)]
        agent = ScopedGenerator(client, self.target, ())
        self.assertIsNone(agent.generate(self.request).failure)
        self.assertEqual(agent.last_safe_candidate, self.valid)
        self.assertIn('invalid_json', agent.generate(self.request).failure.message)
        self.assertIsNone(agent.last_safe_candidate)
        self.assertIn('invalid_context', agent.generate(replace(self.request, requirements=())).failure.message)
        self.assertIsNone(agent.context_audit)
        self.assertIsNone(agent.last_completion)
        self.assertEqual(client.complete.call_count, 2)
