"""Portable P08D-3 receipt checks, without Docker, model calls or local raw runs."""
from collections import Counter
import hashlib
import json
import unittest

from repair.fixtures import PROJECT_ROOT
from repair.reproduction import VERSION
from scripts.verify_p08d3 import CASE, TEST_DIGEST, _saved
from web.experiments import dataset


class ReproductionReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads((PROJECT_ROOT/'evidence/p08d3-reproduction.json').read_bytes())

    def test_original_files_and_repair_sources(self):
        receipt = self.record
        old = _saved('p08c2-first-run.json')
        verified = _saved('p08c2-null-type.json')
        self.assertEqual((receipt['case_id'], receipt['model_calls']), (CASE, 1))
        self.assertEqual(receipt['test_origin']['task_id'], old['task_id'])
        self.assertEqual(old['status'], 'repair_not_reproducible')
        self.assertEqual(old['repair']['attempts'], [])
        test, = old['generation']['files']
        self.assertEqual(hashlib.sha256(test['content'].encode()).hexdigest(), TEST_DIGEST)
        self.assertEqual(receipt['test_origin']['test_sha256'], TEST_DIGEST)
        live, offline = receipt['live'], receipt['offline']
        self.assertEqual(live['patch_diff'], verified['repair']['attempts'][0]['patch_diff'])
        self.assertEqual(live['repair']['model'], 'deepseek-flash')
        usage = live['repair']['usage']
        self.assertEqual(usage['prompt_tokens'] + usage['completion_tokens'], usage['total_tokens'])
        self.assertEqual(offline['repair']['model'], 'replay-of-saved-workflow-proposal')
        self.assertIsNone(offline['repair']['usage'])
        self.assertEqual(len({old['task_id'], live['task_id'], offline['task_id']}), 3)
        for result in (live, offline):
            stages = result['stages']
            self.assertEqual(result['status'], 'verified')
            self.assertEqual(stages['full_before']['snapshot_digest'], old['full_before']['run']['snapshot_digest'])
            self.assertEqual(len(stages), 9)
            self.assertEqual(result['based_on_run_id'], stages['reproduction']['run_id'])
            self.assertEqual(len(result['reproduction_checks']), 2)
            for pair, check in zip((('full_before', 'initial_failure'), ('initial_failure', 'reproduction')),
                                   result['reproduction_checks']):
                self.assertTrue(check['matched'])
                self.assertEqual(check['version'], VERSION)
                self.assertEqual(check['rules'], {'exact': 3, 'object_address': 1})
                self.assertEqual((check['first_run_id'], check['second_run_id']),
                                 tuple(stages[k]['run_id'] for k in pair))
            self.assertEqual((stages['visible']['passed'], stages['independent']['passed']), (11, 30))
            self.assertTrue(all(not r['skipped'] and not r['errors'] for r in stages.values()))
        for stage, run in live['stages'].items():
            self.assertNotEqual(run['run_id'], offline['stages'][stage]['run_id'])
            self.assertTrue(all(run[k] == offline['stages'][stage][k] for k in run if k != 'run_id'))

    def test_positive_and_negative_controls(self):
        controls = self.record['controls']
        self.assertEqual(set(controls), {'dynamic', 'business_id', 'integer', 'hex_value'})
        for key, row in controls.items():
            first, second = row['runs']
            self.assertEqual(first['snapshot_digest'], second['snapshot_digest'])
            self.assertNotEqual(first['run_id'], second['run_id'])
            self.assertEqual(first['failed'], second['failed'])
            self.assertEqual(row['check']['matched'], key == 'dynamic')
            if key != 'dynamic':
                self.assertEqual(row['check']['reason'], 'assertion_changed')
        self.assertEqual(controls['dynamic']['check']['rules'], {'exact': 1, 'uuid4': 3, 'object_address': 1})

    def test_history_is_a_separate_comparison_of_every_original_repair_slot(self):
        history = self.record['history']
        original = {row['slot_id']: row for row in dataset().rows if row['repair']}
        self.assertEqual(len(original), history['reviewed_slots'])
        self.assertCountEqual(original.keys(), [c['slot_id'] for c in history['cases']])
        self.assertEqual(history['slot_counts'], {'exact': 57, 'not_repairable': 9, 'dynamic_values_only': 18})
        self.assertEqual(history['executions'], 254)
        categories, reasons, rules = Counter(), Counter(), Counter()
        for case in history['cases']:
            saved = original[case['slot_id']]
            self.assertEqual((saved['index'], saved['status']), (case['index'], case['original_status']))
            categories[case['result']] += 1
            reasons[case['result']] += case['checks']
            rules.update(case['repeat_rules'])
            self.assertEqual(saved['status'] == 'repair_not_reproducible', case['result'] == 'dynamic_values_only')
        self.assertEqual(categories, history['slot_counts'])
        self.assertEqual(reasons, history['comparison_counts'])
        self.assertEqual(rules, history['repeat_failure_counts'])
        self.assertEqual(len(original) + reasons.total(), history['executions'])
