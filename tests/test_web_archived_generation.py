"""Read-only explanations of previously undifferentiated V2 generation failures."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import unittest

from web.experiments import ExperimentData
from web.explanations import explain


class ArchivedGenerationGuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = ExperimentData(Path(__file__).resolve().parents[1])

    def test_all_generic_failures_are_accounted_for_without_changing_evidence(self):
        counts = Counter()
        for row in self.data.rows:
            if row['status'] != 'generation_failed':
                continue
            detail = self.data.detail(row['slot_id'])
            before = deepcopy(detail)
            guide = explain(detail)
            self.assertEqual(before, detail)
            self.assertIn('未完成', guide['conclusion'])
            failure = detail['generation_rounds'][-1]['failure']
            output = guide['generation'][-1]['output']
            if failure['message'] != 'Invalid scoped generation context or output':
                self.assertNotIn('离线核对', output)
                counts['other'] += 1
                continue
            self.assertIn('离线核对', output)
            if '缺少必填字段' in output:
                for key in ('task_id', 'base_revision', 'rationale'):
                    self.assertIn(key, output)
                counts['missing'] += 1
                if '（files）' in output:
                    counts['no_files'] += 1
            elif '重名' in output:
                counts['conflict'] += 1
                self.assertIn('重名', guide['conclusion'])
                self.assertEqual(len(guide['generation']), 2)
                self.assertNotIn('重名', guide['generation'][0]['output'])
            else:
                self.assertIsNone(detail['saved_model_responses']['generation'][-1]['parsed_response'])
                self.assertIn('无法确定具体原因', output)
                self.assertNotIn('语法错误', output)
                counts['unknown'] += 1
        self.assertEqual(counts, {'missing': 57, 'no_files': 27, 'conflict': 3, 'unknown': 53, 'other': 12})

    def test_path_matching_is_case_insensitive_and_uses_only_earlier_saved_tests(self):
        detail = deepcopy(self.data.detail('0f27bf9e1d30977dfcbac42e67867ca3'))
        item = detail['saved_model_responses']['generation'][-1]
        item['parsed_response']['files'][0]['path'] = detail['tests'][0]['path'].upper()
        self.assertIn('重名', explain(detail)['generation'][-1]['output'])
        detail['tests'][0]['round'] = item['round']
        self.assertNotIn('重名', explain(detail)['generation'][-1]['output'])

    def test_only_required_field_names_are_repeated_in_the_guide(self):
        detail = deepcopy(self.data.detail('18207f1202afad57a68bf6efcc11ac30'))
        item = detail['saved_model_responses']['generation'][-1]
        item['parsed_response'] = {'task_id': 'private-value', 'private-key': 42}
        guide = explain(detail)
        self.assertIn('base_revision', guide['generation'][-1]['output'])
        self.assertNotIn('task_id', guide['generation'][-1]['output'])
        self.assertNotIn('private', str(guide))
