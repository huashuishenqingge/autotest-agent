"""Measurement invariants for the P08D-5 supplement. No model or Docker required."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evaluation.quality import references
from scripts.replay_p08d5 import prepared, execute
from web.experiments import dataset


class TestReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.groups = list(references(dataset()))

    def test_cumulative_reference_and_first_appearance(self):
        self.assertEqual(len(self.groups), 228)
        self.assertEqual(len({s.key for s in self.groups}), 228)
        self.assertEqual(sum(len(s.new_files) for s in self.groups), 254)
        self.assertEqual(sum(s.number == 2 for s in self.groups), 51)
        for item in self.groups:
            self.assertEqual([f['path'] for f in item.new_files],
                             item.row['generation_rounds'][item.number - 1]['generated_paths'])
            if item.number == 2:
                self.assertGreater(len(item.files), len(item.new_files))

    def test_incorrect_snapshot_cannot_run(self):
        sample = self.groups[0]
        task = {'case': {'id': sample.row['task_id'], 'support': {}, 'sources': {'a.py': 'x = 1'},
                         'original_tests': {}, 'target': ('a.py', 'x')},
                'validation': {'reference_sources': {'a.py': 'x = 2'}}}
        with self.assertRaisesRegex(ValueError, 'snapshot'):
            prepared(sample, task)

    def test_duplicate_or_changed_files_are_rejected(self):
        item = self.groups[0]
        task = {'case': {'id': item.row['task_id'], 'support': {}, 'sources': {'a.py': 'x = 1'},
                         'original_tests': {}, 'target': ('a.py', 'x')},
                'validation': {'reference_sources': {'a.py': 'x = 2'}}}
        changed = dict(item.files[0], content='assert True')
        for files in [(changed,), (item.files[0], item.files[0])]:
            with self.assertRaisesRegex(ValueError, 'generated'):
                prepared(replace(item, files=files), task)

    def test_reserved_directory_never_blindly_reruns(self):
        with tempfile.TemporaryDirectory() as tmp, patch('scripts.replay_p08d5.run_tests') as runner:
            sample = self.groups[0]
            directory = Path(tmp) / sample.key
            directory.mkdir()
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                execute(sample, None, Path(tmp))
            runner.assert_not_called()



class TestQuality(unittest.TestCase):
    def test_class_and_parameter_identifiers_and_errors(self):
        from evaluation.quality import generated, file_nodes, observations
        raw = b"""<testsuite><testcase classname="tests.test_upstream" name="ignored"/>
        <testcase classname="tests.generated.test_a.C" name="test_small[4]"/>
        <testcase classname="tests.generated.test_aa" name="test_small[4]"><skipped/></testcase>
        <testcase classname="tests.generated.test_a" name="test_x"><failure
           message="TypeError: unexpected">assert x</failure></testcase>
        <testcase classname="tests.generated.test_a" name="test_y"><failure
           message="assert 1 == 2"/></testcase></testsuite>"""
        nodes, excerpts = generated(raw)
        subset = file_nodes(nodes, 'tests/generated/test_a.py')
        self.assertEqual(len(nodes), 4)
        self.assertEqual(len(excerpts), 2)
        self.assertEqual(observations(subset), {'pass': 1, 'assertion': 1, 'exception': 1})
        self.assertIn(['tests.generated.test_a.C', 'test_small[4]', 'pass'], subset)

    def test_ambiguous_nodes_and_malformed_xml_fail_closed(self):
        from evaluation.quality import generated
        node = b'<testcase classname="tests.generated.test_a" name="test_x"/>'
        for raw in [b'<testsuite>'+node+node+b'</testsuite>', b'<!DOCTYPE a><testsuite/>',
                    b'<testsuite><testcase classname="tests.generated.test_a"/></testsuite>',
                    b'<testsuite><testcase classname="tests.generated.test_a" name="test">'
                    b'<error/><skipped/></testcase></testsuite>']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                generated(raw)

    def test_no_blank_or_errored_file_counts_as_collected(self):
        from evaluation.quality import collected
        self.assertFalse(collected([]))
        self.assertFalse(collected([['m', 'n', 'error']]))
        self.assertTrue(collected([['m', 'n', 'skipped']]))

    def test_same_counts_different_nodes_not_stable(self):
        from evaluation.quality import stability
        good = dict(exit_code=0, cleanup_ok=True, unapproved_skips=False,
                    generated_sha256='x', current_kind=None)
        cases = [({}, 'stable_pass'), ({'generated_sha256': 'y'}, 'changed'),
                 ({'unapproved_skips': True}, 'unapproved_skip'), ({'exit_code': 125}, 'incomplete'),
                 ({'cleanup_ok': False}, 'incomplete')]
        for update, expected in cases:
            self.assertEqual(stability([good, good, dict(good, **update)], True), expected)
        self.assertEqual(stability([good] * 3, False), 'not_executed')
        failed = dict(good, exit_code=1, current_kind='test_assertion')
        self.assertEqual(stability([failed] * 3, True), 'stable_failure')
        self.assertEqual(stability([failed, good, good], True), 'changed')
        with self.assertRaises(ValueError):
            stability([good], True)

    def test_only_same_executed_generated_node_counts_as_distinguishing(self):
        from evaluation.quality import hits
        before = [['m', 'a', 'pass'], ['m', 'b', 'pass'], ['m', 'c', 'skipped']]
        after = [['m', 'a', 'assertion'], ['m', 'b', 'exception:TypeError'],
                 ['m', 'c', 'assertion'], ['other', 'a', 'assertion']]
        self.assertEqual(hits(before, after), {('m', 'a')})
        self.assertEqual(hits(before, []), set())

    def test_syntax_is_only_a_screen(self):
        from evaluation.quality import structure
        source = """def test_a():
    assert True
    assert value == value
    assert obj() == obj()
    with pytest.raises(ValueError):
        foo()
def test_b():
    pass
def helper():
    assert False
"""
        self.assertEqual(structure(source), {'functions': 2, 'asserts': 3, 'raises': 1, 'unchecked': 1,
                                              'constants': 1, 'same_expression': 2})



class TestReceipts(unittest.TestCase):
    def setUp(self):
        from evaluation.quality import fingerprint
        self.suite = next(references(dataset()))
        self.nodes = [[self.suite.files[0]['path'][:-3].replace('/', '.'), 'test_a', 'pass']]
        self.record = {'run_id': 'e' * 32, 'snapshot_digest': self.suite.original['snapshot_digest'],
                       'manifest_sha256': 'a' * 64, 'junit_sha256': 'b' * 64, 'log_sha256': 'c' * 64,
                       'generated_sha256': fingerprint(self.nodes), 'exit_code': 0, 'passed': 4,
                       'failed': 0, 'errors': 0, 'skipped': 0, 'cleanup_ok': True,
                       'current_kind': None, 'unapproved_skips': False, 'examples': {}}

    def test_bound_snapshot_counts_and_nodes(self):
        from evaluation.quality_receipts import check_result
        check_result(self.record, self.nodes, self.suite)
        for update in [{'snapshot_digest': '6'*64}, {'passed': 0}, {'failed': 1},
                       {'generated_sha256': '3'*64}, {'exit_code': 1}, {'current_kind': 'environment'},
                       {'log_sha256': 'raw'}, {'cleanup_ok': False}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                check_result(dict(self.record, **update), self.nodes, self.suite)

    def test_unknown_class_or_invalid_ordinal_does_not_count(self):
        from evaluation.quality import fingerprint
        from evaluation.quality_receipts import check_result
        for nodes in [[['tests.generated.test_other', 'test_other', 'pass']], self.nodes * 2,
                      [[*self.nodes[0][:2], 'unknown']]]:
            with self.assertRaises(ValueError):
                check_result(dict(self.record, generated_sha256=fingerprint(nodes)), nodes, self.suite)

    def test_reference_archive_requires_the_exact_archived_run(self):
        from evaluation.quality_receipts import check_result
        with self.assertRaises(ValueError):
            check_result(self.record, self.nodes, self.suite, archive=self.suite.original)

    def test_unfinished_replay_may_not_carry_a_passing_node(self):
        from evaluation.quality import fingerprint
        from evaluation.quality_receipts import check_result
        stopped = dict(self.record, exit_code=125, current_kind='environment', passed=0)
        with self.assertRaises(ValueError):
            check_result(stopped, self.nodes, self.suite)
        check_result(dict(stopped, generated_sha256=fingerprint([])), [], self.suite)

    def test_incomplete_population_rejected(self):
        from evaluation.quality_receipts import check_population, SCHEMA
        from experiments.runtime_v2 import IMAGE
        with self.assertRaisesRegex(ValueError, 'population'):
            check_population(dataset(), {'schema': SCHEMA, 'image_id': IMAGE, 'sets': {}, 'outcomes': {}})



class TestHumanJudgment(unittest.TestCase):
    def setUp(self):
        self.queue = [{'review_key': str(k) * 64, 'queue': kind, 'group': 'B1', 'project_id': 'click'}
                      for k, kind in enumerate(['alert', 'alert', 'alert', 'alert', 'blocked', 'exception'])]
        self.review = {'review_key': self.queue[0]['review_key'], 'verdict': 'false_alarm',
                       'reason': 'Wrong expected value', 'reviewer': 'test reviewer'}

    def document(self, *items):
        from evaluation.quality_review import REVIEW_SCHEMA, source
        return {'schema': REVIEW_SCHEMA, 'source': source(self.queue), 'items': list(items)}

    def test_no_reviews_is_not_a_zero_rate(self):
        from evaluation.quality_review import human_summary
        summary = human_summary(self.queue, [])
        self.assertIsNone(summary['alert']['false_alarm_rate'])
        self.assertEqual(summary['alert']['pending'], 4)

    def test_partial_reviews_separate_blocked_and_uncertain(self):
        from evaluation.quality_review import human_summary
        doc = self.document(self.review, *[dict(self.review, review_key=self.queue[i]['review_key'], verdict=v)
                                          for i, v in [(1, 'supported'), (2, 'uncertain'),
                                                       (3, 'excluded'), (4, 'false_alarm')]])
        summary = human_summary(self.queue, [doc])
        self.assertEqual(summary['alert']['judged'], 2)
        self.assertEqual(summary['alert']['false_alarm_rate'], .5)
        self.assertEqual(summary['blocked']['false_alarm_rate'], 1)
        self.assertIsNone(summary['exception']['false_alarm_rate'])

    def test_reject_duplicates_stale_keys_and_missing_judgment(self):
        from evaluation.quality_review import human_summary
        doc = self.document(self.review)
        invalid = [dict(doc, source='other'), self.document(self.review, self.review),
                   self.document(dict(self.review, reviewer='  ')), self.document(dict(self.review, reason='')),
                   self.document(dict(self.review, verdict='confirmed')),
                   self.document(dict(self.review, review_key='x' * 64))]
        for bad in invalid:
            with self.assertRaises(ValueError):
                human_summary(self.queue, [bad])
        with self.assertRaises(ValueError):
            human_summary(self.queue, [doc, doc])

    def test_review_html_keeps_inert_code_out_of_scripts(self):
        from scripts.review_p08d5 import render
        html = render([dict(self.queue[0], text='</script><script>alert(17)</script>')])
        self.assertNotIn('<script>alert(17)', html)
        self.assertIn("default-src 'none'", html)



class TestMeasurement(unittest.TestCase):
    def test_old_round_hit_is_not_new_credit(self):
        from evaluation.quality import Reference
        from evaluation.quality_metrics import measure
        files = tuple({'path': 'tests/generated/test_' + k + '.py', 'round': n, 'sha256': k * 64,
                       'content': 'def test_value(): assert f() == 1'} for n, k in [(1, 'a'), (2, 'b')])
        row = {'index': 1, 'group': 'B2', 'generation_rounds': [{}, {}], 'status': 'verified', 'repair': {}}
        suite = Reference(row, 2, files, {'failure_kind': None}, {'failure_kind': 'test_assertion'})
        a = {'generated_sha256': 'a', 'exit_code': 0, 'current_kind': None,
             'cleanup_ok': True, 'unapproved_skips': False}
        b = dict(a, generated_sha256='b', exit_code=1, current_kind='test_assertion')
        rec = {'reference': [a] * 3, 'mutant': b}
        before = [['tests.generated.test_' + k, 'test_value', 'pass'] for k in 'ab']
        after = deepcopy(before)
        after[0][-1] = 'assertion'
        counts = measure(suite, rec, {'a': before, 'b': after})
        self.assertEqual(counts['stable_pass'], 1)
        self.assertEqual(counts['files'], 1)
        self.assertEqual(counts['functions'], 1)
        self.assertEqual(counts['paired_with_hit'], 1)
        self.assertEqual(counts['new_hit_files'], 0)
        self.assertEqual(counts['new_hit_nodes'], 0)

    def test_interruption_stays_in_denominator(self):
        from evaluation.quality_metrics import rates
        from collections import Counter
        counts = Counter(suites=3, calls=5, stable_pass=1, stable_failure=1, incomplete=1,
                         collected_suites=3, paired=2)
        result = rates(counts)
        self.assertEqual(result['stable_pass_per_suite'], 1/3)
        self.assertEqual(result['consistent_per_comparable'], 1)
        self.assertEqual(result['collected_per_call'], 3/5)
        self.assertIsNone(rates(Counter())['collected_per_call'])

    def test_supplement_is_only_applied_to_matching_unknown_usage(self):
        from evaluation.quality_metrics import consumption
        row = {'slot_id': 's', 'requests': [{'request_index': 1, 'usage': {'total_tokens': 7}},
                                            {'request_index': 2, 'usage': None}]}
        self.assertEqual(consumption(row, {}), (2, 7, 1))
        self.assertEqual(consumption(row, {('s', 2): 9}), (2, 16, 0))
        with self.assertRaises(ValueError):
            consumption(row, {('s', 1): 13})

    def test_frozen_usage_total_and_non_billable_unknowns(self):
        from evaluation.quality_metrics import adjustments, consumption
        data = dataset()
        extras = adjustments(data)
        totals = [consumption(row, extras) for row in data.rows]
        self.assertEqual(tuple(map(sum, zip(*totals))), (421, 1052713, 3))



class TestDelegatedReview(unittest.TestCase):
    def test_assisted_reviews_not_accepted_as_human_votes(self):
        from evaluation.quality_review import human_summary, reviewed_document
        doc = reviewed_document(dataset())
        self.assertEqual(len(doc['items']), 145)
        with self.assertRaises(ValueError):
            human_summary([], [doc])

    def test_require_matching_node_source_and_tests(self):
        from evaluation.quality_review import check_assessment, reviewed_document
        data = dataset()
        suite = next(references(data))
        item = reviewed_document(data)['items'][suite.key]
        entry = {'review_key': item['review_key'], 'queue': item['queue'], 'failures': [item['witness']],
                 'tests': list(suite.files)}
        ref = [[*item['witness'][:2], 'pass']]
        check_assessment(entry, item, ref, item['source_line'])
        for changed in [dict(item, review_key='other'),dict(item, test_line=0),dict(item, cause='test_usage'),
                        dict(item, reason=' '),dict(item, witness=['x', 'test_a', 'assertion'])]:
            with self.assertRaises(ValueError):
                check_assessment(entry, changed, ref, item['source_line'])
        with self.assertRaises(ValueError):
            check_assessment(entry, item, [], item['source_line'])
        with self.assertRaises(ValueError):
            check_assessment(entry, item, ref, 1)

    def test_content_duplicate_in_different_path_is_flagged(self):
        from evaluation.quality_metrics import repeated_files
        sample = next(s for s in references(dataset()) if s.key == '318-2')
        self.assertEqual(repeated_files(sample), {sample.new_files[0]['path']})
        self.assertEqual(sample.files[0]['sha256'], sample.new_files[0]['sha256'])
        self.assertNotEqual(sample.files[0]['path'], sample.new_files[0]['path'])



class TestInterruptions(unittest.TestCase):
    def test_never_select_real_test_failures_for_diagnostics(self):
        from evaluation.quality_receipts import interrupted
        for code in (0, 1, 2, 3, 5):
            self.assertFalse(interrupted({'exit_code': code, 'passed': 0, 'failed': 2, 'errors': 0, 'skipped': 0}))
        timeout = {'exit_code': 124, 'passed': 0, 'failed': 0, 'errors': 0, 'skipped': 0}
        self.assertTrue(interrupted(timeout))
        with self.assertRaises(ValueError):
            interrupted(dict(timeout, passed=1))

    def test_diagnostic_does_not_replace_primary_timeout(self):
        from evaluation.quality_metrics import measure
        sample = next(references(dataset()))
        cls = sample.files[0]['path'][:-3].replace('/', '.')
        nodes = {'a': [[cls, 'test_a', 'pass']], 'm': [[cls, 'test_a', 'assertion']]}
        ok = {'generated_sha256': 'a', 'exit_code': 0, 'current_kind': None,
              'cleanup_ok': True, 'unapproved_skips': False}
        entry = {'reference': [ok, dict(ok, exit_code=124, current_kind='timeout'), ok],
                 'mutant': dict(ok, exit_code=1, generated_sha256='m', current_kind='test_assertion'),
                 'diagnostics': {'B': ok}}
        measured = measure(sample, entry, nodes)
        self.assertEqual(measured['incomplete'], 1)
        self.assertEqual(measured['stable_pass'], 0)
        self.assertEqual(measured['diagnostic_matches'], 1)



class TestProjectSidecar(unittest.TestCase):
    def test_distinct_project_validation_and_run_labels(self):
        from collections import Counter, defaultdict
        from evaluation.quality_metrics import adjustments, project_rows
        data = dataset()
        with patch('evaluation.quality_metrics.validate_five_projects') as guard:
            records = project_rows(data, defaultdict(Counter), adjustments(data))
        self.assertEqual(guard.call_count, 72)
        for call in guard.call_args_list:
            self.assertEqual({p.project_id for p in call.args[0]}, set(data.projects))
        self.assertEqual(len(records), 360)
        self.assertEqual(sum(r['confirmed_defects'] for r in records), 84)
        self.assertEqual(sum(r['fixed_defects'] for r in records), 65)
        self.assertEqual(sum(r['budget_overrun'] for r in records), 0)
        self.assertEqual(sum(r['request_limit'] for r in records), 1080)
        self.assertEqual(sum(r['known_tokens'] for r in records), 1052713)
        for r in records:
            self.assertIn(r['run_id'], data.runs)
            if r['status'] == 'verified':
                self.assertEqual(r['final_stage'], 'independent_validation')
            if r['group'] == 'B0':
                self.assertEqual(r['run_id'], r['baseline_run_id'])
                self.assertIsNone(r['line_delta_pp'])

    def test_budget_overrun_is_visible_despite_frozen_group(self):
        from evaluation.quality_metrics import request_stats
        over = {'slot_id': 'a', 'requests': [{'request_index': n, 'usage': None} for n in [1,2,3]]}
        values = request_stats(over, {'generation_rounds': 1, 'repair_attempts': 1}, {})
        self.assertEqual(values['request_limit'], 2)
        self.assertEqual(values['budget_overrun'], 1)

    def test_variability_does_not_pool_independent_model_draws(self):
        from evaluation.quality_metrics import variation
        sample = {str(k): {'semantic_rate': k*0.25} for k in [1,2,3]}
        result = variation(sample, 'semantic_rate')
        self.assertEqual(result['first'], .25)
        self.assertEqual(result['mean'], .5)
        self.assertAlmostEqual(result['population_sd'], .20412414523)



class TestIsolatedWitness(unittest.TestCase):
    def test_require_separate_generated_run_on_same_snapshot(self):
        from evaluation.quality_receipts import check_isolated
        data = dataset()
        suite = next(references(data))
        rid, = (v['run_id'] for v in suite.row['execution_refs'] if v['label'] == 'generated-only')
        isolated = dict(data.runs[rid], generated_sha256='a'*64)
        full = dict(suite.mutant, generated_sha256='a'*64)
        entry = {'mutant': full, 'generated_only': isolated}
        self.assertEqual(check_isolated(data, suite, entry)['run_id'], rid)
        for changed in [None, full, dict(isolated, generated_sha256='b'*64),
                        dict(isolated, snapshot_digest='f'*64)]:
            with self.assertRaises(ValueError):
                check_isolated(data, suite, dict(entry, generated_only=changed))

    def test_first_round_of_two_does_not_claim_the_final_alert(self):
        from evaluation.quality_receipts import check_isolated
        data = dataset()
        suite = next(s for s in references(data) if s.row['index'] == 241 and s.number == 1)
        self.assertIsNone(check_isolated(data, suite, {}))
        with self.assertRaises(ValueError):
            check_isolated(data, suite, {'generated_only': suite.mutant})



class TestWitnessExcerpt(unittest.TestCase):
    def test_selects_reviewed_failure_instead_of_first_exception(self):
        from evaluation.quality import generated
        from evaluation.quality_review import display_examples
        raw = b"""<testsuite>
        <testcase classname="tests.generated.test_a" name="test_1"><failure message="assert 1 == 2"/></testcase>
        <testcase classname="tests.generated.test_a" name="test_2"><failure message="assert 1 == 3"/></testcase>
        </testsuite>"""
        details = {}
        nodes, examples = generated(raw, details=details)
        selected = {'witness': nodes[1], 'message': details[tuple(nodes[1])]}
        visible = display_examples(examples, selected)
        self.assertEqual(visible['assertion'][1:], ['test_2', 'assert 1 == 3'])
        self.assertEqual(examples['assertion'][1], 'test_1')
        self.assertEqual(generated(raw), (nodes, examples))



class TestSensitivity(unittest.TestCase):
    def test_two_round_alert_preserves_incomplete_first_round(self):
        from collections import Counter
        from evaluation.quality_metrics import slot_counts
        data = dataset()
        row = next(r for r in data.rows if r['index'] == 241)
        self.assertIsNotNone(row['repair'])
        counts = {row['slot_id']: Counter(suites=2, collected_suites=2, stable_pass=1,
                                          incomplete=1, final_alert_stable=1)}
        measured = slot_counts(data, row, counts)
        self.assertEqual(measured['final_alert_stable'], 1)
        self.assertEqual(measured['all_rounds_alert_stable'], 0)
        counts[row['slot_id']].update(stable_pass=1, incomplete=-1)
        self.assertEqual(slot_counts(data, row, counts)['all_rounds_alert_stable'], 1)

    def test_diagnostic_summary_keeps_the_interrupted_identity(self):
        from evaluation.quality_metrics import diagnostic_rows
        base = {'exit_code': 0, 'generated_sha256': 'g', 'cleanup_ok': True,
                'current_kind': None, 'unapproved_skips': False}
        lost = dict(base, run_id='lost', exit_code=125, current_kind='environment')
        new = dict(base, run_id='new')
        item = {'identity': {'slot_id': 'slot'}, 'reference': [base, base, lost], 'diagnostics': {'C': new}}
        row, = diagnostic_rows({'sets': {'index': item}})
        self.assertEqual((row['pass'], row['exit_code'], row['run_id']), ('C', 125, 'lost'))
        self.assertEqual(row['diagnostic_run_id'], 'new')
        self.assertTrue(row['matched_archive'])



class TestPublishedQualitySupplement(unittest.TestCase):
    """These checks need only the shared sanitized receipt, never the local run tree."""
    @classmethod
    def setUpClass(cls):
        from scripts.audit_p08d5 import audit
        cls.summary = audit()

    def test_shared_observation_counts(self):
        t = self.summary['overall']['test_quality']
        self.assertEqual((t['calls'], t['suites'], t['files'], t['collected_files']), (353, 228, 254, 254))
        self.assertEqual((t['stable_pass'], t['stable_failure'], t['incomplete']), (170, 49, 9))
        self.assertEqual((t['nodes'], t['nodes_skipped'], t['executed_files']), (2462, 352, 254))
        self.assertEqual((t['final_alert_stable'], t['all_rounds_alert_stable']), (80, 78))
        self.assertEqual(self.summary['overall']['rates']['stable_pass_per_suite'], 170/228)
        self.assertEqual(self.summary['overall']['rates']['consistent_per_comparable'], 1)
        self.assertIsNone(self.summary['by_method']['B0']['rates']['collected_per_file'])

    def test_human_review_is_distinct_from_assistant_review(self):
        report = self.summary
        self.assertIsNone(report['human']['alert']['false_alarm_rate'])
        self.assertEqual(report['human']['alert']['pending'], 84)
        self.assertEqual(report['assisted']['alert']['judged'], 84)
        self.assertEqual(report['assisted']['alert']['false_alarm_rate'], 0)
        self.assertEqual(report['isolated_matches'], 84)
        self.assertEqual(report['assisted']['alert']['tasks'], 25)
        self.assertEqual(report['assisted']['blocked']['causes'],
                         {'wrong_expectation': 33, 'test_usage': 16, 'outside_scope': 1})
        self.assertEqual(report['assisted']['exception']['supported'], 11)

    def test_duplicates_and_failed_requests_do_not_disappear(self):
        t = self.summary['overall']['test_quality']
        self.assertEqual((t['request_invalid_output'], t['request_environment']), (122, 3))
        self.assertEqual(self.summary['distinct_test_contents'], 253)
        self.assertEqual((t['new_hit_files'], t['paired_files']), (172, 195))
        self.assertEqual((t['distinct_hit_files'], t['distinct_paired_files']), (171, 194))
        self.assertEqual((t['new_hit_nodes'], t['distinct_hit_nodes']), (880, 874))

    def test_frozen_totals_and_missing_coverage(self):
        self.assertEqual(self.summary['overall']['confirmed_tasks'], 19)
        self.assertEqual(self.summary['overall']['semantic_confirmed'], 65)
        self.assertEqual(self.summary['by_method']['B2']['coverage']['paired_records'], 49)
        self.assertEqual(self.summary['by_method']['B2']['coverage']['missing_records'], 41)
        self.assertAlmostEqual(self.summary['project_medians']['B2']['line_delta_pp_mean'], .0618, places=4)
        self.assertEqual({r['index'] for r in self.summary['records'] if r['unknown_requests']}, {201,314,343})
        self.assertIsNone(self.summary['price'])
        self.assertIsNone(self.summary['top_1'])
        self.assertIsNone(self.summary['top_3'])
