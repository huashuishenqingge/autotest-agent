"""Behavior of the repair gate on independent executions of the same visible suite."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from experiments import runner, runner_v2
from repair.session import run_repair_session
from tests import test_experiment_runner, test_repair_session


ONE = '11111111-2222-4333-8444-555555555555'
TWO = 'aaaaaaaa-bbbb-4ccc-9ddd-eeeeeeeeeeee'
OBJECT = 'from app import f\ndef test_new():\n    assert f(1) is None\n'
UUID_TEST = '''import uuid
from app import f
def test_new():
    value = uuid.uuid4()
    result = f(value)
    assert result is value
'''


def failure(message, *, source=OBJECT, line=None, name='test_new', kind='', trace=None):
    """Pytest --tb=short, including a passing baseline test."""
    line = line or len(source.splitlines())
    if trace is None:
        trace = (f'test_new.py:{line}: in test_new\n    ' + source.splitlines()[line-1].strip()
                 + '\nE   ' + message.replace('\n', '\nE   '))
    tree = ET.Element('testsuite')
    ET.SubElement(tree, 'testcase', classname='test_old', name='test_old')
    node = ET.SubElement(tree, 'testcase', classname='test_new', name=name)
    failure = ET.SubElement(node, 'failure', message=message)
    if kind:
        failure.set('type', kind)
    failure.text = trace
    return ET.tostring(tree, encoding='utf-8')


def address(value, other=None):
    return failure(f'assert <object object at {value}> is None\n +  where <object object at {other or value}> = f(1)')


def identity(value, other=None, *, source=UUID_TEST):
    return failure(f"AssertionError: assert '{value}' is UUID('{other or value}')", source=source)


class ReproductionTests(unittest.TestCase):
    def session(self, *evidence, source=OBJECT, wrong=False, adjust=None, prior=None, **options):
        fixture = test_repair_session.SessionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        (fixture.root / 'test_new.py').write_bytes(source.encode())
        reports = iter(evidence)

        def execute(*args, **kwargs):
            result = fixture.runner(*args, **kwargs)
            if result.run.failed:
                (Path(result.artifact_directory) / 'junit.xml').write_bytes(next(reports))
            if adjust is not None:
                return adjust(fixture.sequence, result)
            return result

        root = Path(fixture.temp.name)
        if prior is not None:
            result = fixture.runner(fixture.root, fixture.repo, image_id='unused', artifact_root=root/'prior')
            (Path(result.artifact_directory) / 'junit.xml').write_bytes(prior)
            options['prior_failure'] = result
        with patch('repair.session.run_tests', side_effect=execute):
            record = run_repair_session(fixture.root, fixture.repo, original_tests=('test_old.py',),
                requirements=('f(1) meets the boundary requirement',), holdout_tests=(('test_private.py',
                'def test_private(): assert False\n'),), client=fixture.client(wrong=wrong), image_id='unused',
                artifact_root=root/'repairs', **options)
        saved = json.loads((root/'repairs'/record['task_id']/'repair.json').read_bytes())
        self.assertEqual(saved['status'], record['status'])
        return saved, fixture.calls

    def rejected(self, *args, **kwargs):
        record, calls = self.session(*args, **kwargs)
        self.assertEqual((record['status'], calls), ('not_reproducible', []))
        self.assertFalse(record['reproduction_checks'][-1]['matched'])

    def test_address_change_preserves_identity_and_binds_to_latest_run(self):
        record, calls = self.session(address('0x123456'), address('0xabcdef'))
        self.assertEqual(record['status'], 'verified')
        self.assertEqual([c['based_on_run_id'] for c in calls], [record['reproduction']['run']['run_id']])
        check, = record['reproduction_checks']
        self.assertEqual(check['rules'], {'object_address': 1})
        self.assertTrue(check['matched'])
        self.assertNotEqual(check['first_junit_sha256'], check['second_junit_sha256'])
        for hidden in ('0x123456', '0xabcdef', 'test_private', 'object at '):
            self.assertNotIn(hidden, json.dumps(check))

    def test_generator_object_repr_changes_but_the_expression_is_fixed(self):
        source = OBJECT.replace('f(1) is None', 'all(f(n) for n in [1])')
        def report(a):
            return failure('assert False\n +  where False = all(<generator object test_new.<locals>.<genexpr> at '
                           + a + '>)', source=source)
        record, _ = self.session(report('0x111111'), report('0xaaaaaa'), source=source)
        self.assertEqual(record['status'], 'verified')

    def test_direct_random_uuid_for_identity_and_type_assertions(self):
        for statement, message in (
                ('result is value', "assert '{u}' is UUID('{u}')"),
                ('isinstance(result, uuid.UUID)', "assert False\n +  where False = isinstance('{u}', "
                 "<class 'uuid.UUID'>)\n +    where <class 'uuid.UUID'> = uuid.UUID"),
                ('not isinstance(result, str)', "assert not True\n +  where True = isinstance('{u}', str)")):
            with self.subTest(statement):
                src = UUID_TEST.replace('result is value', statement)
                record, calls = self.session(*(failure('AssertionError: ' + message.format(u=u), source=src)
                                                for u in (ONE, TWO)), source=src)
                self.assertEqual((record['status'], len(calls)), ('verified', 1))
                self.assertEqual(record['reproduction_checks'][0]['rules'], {'uuid4': 1})

    def test_literal_whitespace_is_part_of_the_assertion(self):
        self.rejected(failure("assert 'a  b' == 'c'"), failure("assert 'a b' == 'c'"))

    def test_address_in_a_custom_message_or_unrelated_trace_is_not_ignored(self):
        def custom(addr):
            return failure(f'assert False\ninvoice: <object object at {addr}>')
        self.rejected(custom('0x12345'), custom('0xabcde'))
        self.rejected(address('0x12345').replace(b'test_new.py:3', b'test_new.py:2'),
                      address('0xabcde').replace(b'test_new.py:3', b'test_new.py:2'))

    def test_guard_against_different_behavior_even_with_same_counts(self):
        value = address('0x123456')
        for label, first, second in (
            ('split alias', value, address('0xaaaaaa', '0xbbbbbb')),
            ('merged alias', address('0x123456', '0x222222'), address('0xaaaaaa')),
            ('class', value, address('0xaaaaaa').replace(b'object object', b'Widget object')),
            ('parameter', value, value.replace(b'name="test_new"', b'name="test_new[1]"')),
            ('test line', value, value.replace(b'.py:3:', b'.py:4:')),
            ('exception type', value, failure('assert False', kind='TypeError')),
            ('failure type alone', value, value.replace(b'<failure ', b'<failure type="AssertionError" ')),
            ('other observed value', value, address('0xaaaaaa').replace(b'f(1)', b'f(2)')),
            ('test collection', value, value.replace(b'test_old', b'test_other')),
            ('literal address', failure("assert '0x123456' == 'x'"), failure("assert '0xaaaaaa' == 'x'")),
            ('quoted repr', failure("assert '<X object at 0x123456>' is None"),
             failure("assert '<X object at 0xabcdef>' is None")),
            ('ordinary number', failure('assert 42 == 1'), failure('assert 43 == 1')),
            ('ordinary UUID', failure(f"assert '{ONE}' == 'a'"), failure(f"assert '{TWO}' == 'a'")),
            ('address outside actual test', value.replace(b'test_new.py',b'other.py'),
             address('0xaaaaaa').replace(b'test_new.py',b'other.py')),
            ('conflicting trace', value, address('0xaaaaaa').replace(b'0xaaaaaa', b'0x222222', 1)),
        ):
            with self.subTest(label):
                self.rejected(first, second)

    def test_uuid_is_never_a_generic_wildcard(self):
        for label, source in (
                ('no random input', UUID_TEST.replace('uuid.uuid4()', f"uuid.UUID('{ONE}')")),
                ('wrong import', UUID_TEST.replace('import uuid', 'import other as uuid')),
                ('overridden import', UUID_TEST.replace('from app import f', 'from app import f, uuid')),
                ('unrelated uuid4 call', UUID_TEST.replace('f(value)', 'f(123)')),
                ('variable replaced', UUID_TEST.replace('result =', 'value = 1\n    result =')),
                ('wrong assertion', UUID_TEST.replace('result is value', 'result == value')),
                ('uuid in other test', UUID_TEST.replace('def test_new():', 'def test_other():')),
                ('extra assertion condition', UUID_TEST.replace('result is value', 'result is value and ok')),
                ('reassigned module', UUID_TEST.replace('value = uuid', 'uuid = other\n    value = uuid'))):
            with self.subTest(label):
                self.rejected(identity(ONE, source=source), identity(TWO, source=source), source=source)
        for candidate in (identity(TWO, ONE), identity(TWO.replace('4ccc', '1ccc')),
                          identity(TWO.replace('9ddd', '0ddd'))):
            self.rejected(identity(ONE), candidate, source=UUID_TEST)

    def test_full_detection_must_match_the_session(self):
        current = address('0x111111')
        self.rejected(current, current, prior=failure('assert True is None'))
        result, calls = self.session(current, address('0x777777'), prior=address('0x333333'))
        self.assertEqual(len(calls), 1)
        self.assertEqual([v['stage'] for v in result['reproduction_checks']], ['full_before', 'repeat'])

    def test_rollback_checks_refreshed_evidence_against_original(self):
        value = address('0x111111')
        result, calls = self.session(value, address('0x222222'), failure('assert 2 == 0'),
                                     address('0x333333'), failure('assert 3 == 0'),
                                     failure('assert 4 == 0'), wrong=True)
        self.assertEqual(result['status'], 'not_reproducible')
        self.assertEqual([c['based_on_run_id'] for c in calls], ['r3', 'r6'])
        self.assertEqual([v['matched'] for v in result['reproduction_checks']], [True, True, False])
        self.assertEqual(result['reproduction_checks'][-1]['stage'], 'after_rollback')
        self.assertTrue(all(a['rollback_ok'] for a in result['attempts']))

    def test_v2_frozen_keeps_original_exact_comparison(self):
        result, calls = self.session(address('0x111111'), address('0x222222'), frozen_reproduction=True)
        self.assertEqual((result['status'], calls), ('not_reproducible', []))
        self.assertNotIn('reproduction_checks', result)

    def test_frozen_and_new_experiment_routes(self):
        for module, scope in ((runner, 'P08B frozen formal experiment'),
                              (runner_v2, 'P08B V2 frozen formal experiment'),
                              (runner, 'P08B v2 nonformal validity replay'),
                              (runner_v2, 'P08A nonformal admission only')):
            fixture = test_experiment_runner.ExperimentRunnerTests()
            fixture.setUp()
            with (self.subTest(scope=scope), tempfile.TemporaryDirectory() as directory,
                  patch.object(module, 'run_tests', side_effect=fixture.runner),
                  patch('repair.session.run_tests', side_effect=fixture.runner)):
                record = module.run_experiment(fixture.case(), fixture.validation(), group='B1',
                    client=fixture.client(), image_id='unused', artifact_root=Path(directory), scope=scope)
                self.assertEqual(record['status'], 'verified')
                self.assertEqual('reproduction_checks' in record['repair'], scope.startswith('P08A'))

    def test_multi_failure_all_nodes_must_match_regardless_of_order(self):
        def pair(a, b, reverse=False):
            tree = ET.fromstring(address(a))
            other = ET.fromstring(failure('assert ' + b + ' == 0', name='test_new[other]'))[1]
            tree.insert(0 if reverse else 2, other)
            return ET.tostring(tree)
        def two(n, r):
            return replace(r, run=replace(r.run, failed=2)) if r.run.failed else r
        result, _ = self.session(pair('0xabc', '1'), pair('0xdef', '1', True), adjust=two)
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['reproduction_checks'][0]['rules'], {'exact': 1, 'object_address': 1})
        self.rejected(pair('0xabc', '1'), pair('0xdef', '2', True), adjust=two)

    def test_model_excerpt_is_from_the_already_checked_report(self):
        from agents.repairer import Repairer
        seen = []
        def factory(client, context, *, failure_evidence):
            seen.extend(failure_evidence)
            return Repairer(client, context)
        latest = []
        def track_file(n, result):
            latest.append(Path(result.artifact_directory) / 'junit.xml')
            return result
        def event(name, *values):
            if name == 'current_failure':
                latest[-1].write_bytes(failure('assert fabricated_message'))
        result, _ = self.session(address('0x111111'), address('0x222222'), event_hook=event,
                                 repairer_factory=factory, adjust=track_file)
        self.assertEqual(result['status'], 'verified')
        self.assertIn('0x222222', seen[0][2])
        self.assertIn('\n +  where', seen[0][2])
        self.assertNotIn('fabricated_message', seen[0][2])

    def test_an_empty_trace_cannot_prove_the_failed_assertion(self):
        incomplete = failure('assert False', trace='')
        self.rejected(incomplete, incomplete)

    def test_independent_failures_cannot_reuse_earlier_execution_ids(self):
        value = address('0x123456')
        def reuse(n, result):
            return replace(result, run=replace(result.run, run_id='r1')) if n == 4 else result
        self.rejected(value, value, prior=value, adjust=reuse)

    def test_restored_green_suite_records_the_failed_check_before_stopping(self):
        value = address('0x123456')
        def green(n, result):
            if n != 6:
                return result
            return replace(result, run=replace(result.run, passed=2, failed=0, failure=None, exit_code=0))
        result, calls = self.session(value, value, value, value, adjust=green, wrong=True)
        self.assertEqual(result['status'], 'restored_state_not_repairable')
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['reproduction_checks'][-1]['reason'], 'not_repairable')

    def test_bad_evidence_never_reaches_model(self):
        value = address('0x123456')
        for other in (b'', b'<broken', b'<!DOCTYPE a><testsuite/>', b'x'*2000001,
                      b'<?xml version="1.0" encoding="bad-name"?>' + value,
                      value.replace(b'<testsuite>', b'<testsuite failures="20">'),
                      value.replace(b'</testsuite>', b'<failure message="assert False"/></testsuite>'),
                      value.replace(b'<failure ', b'<error/><failure '),
                      value.replace(b'<testcase classname="test_old" name="test_old" />', b''),
                      value.replace(b' name="test_new"', b'')):
            with self.subTest(size=len(other)):
                self.rejected(value, other)
        for label, changed in (('reused run', {'run_id':'r2'}), ('different input', {'snapshot_digest':'x'}),
                               ('unreviewed skip', {'skipped':1}), ('changed count', {'passed':2})):
            with self.subTest(label):
                def adjust(n, r):
                    return replace(r, run=replace(r.run, **changed)) if n == 3 else r
                self.rejected(value, value, adjust=adjust)
        self.rejected(value, value, adjust=lambda n,r: replace(r,cleanup_ok=False) if n==3 else r)
