import copy
import unittest
from pathlib import Path

from web import explanations
from web.experiments import ExperimentData
from web.explanations import explain, TASK_GUIDES
from workflow.case_catalog import EXAMPLES


class ControlledCaseGuideTests(unittest.TestCase):
    def test_each_catalog_entry_has_its_own_public_test_and_repair_guide(self):
        guides = []
        for suite in EXAMPLES.values():
            for case_id in suite:
                with self.subTest(case_id=case_id):
                    guide = explanations.case_guide(case_id)
                    self.assertEqual(set(guide), {'testing', 'repair'})
                    for text in guide.values():
                        self.assertRegex(text, r'[\u4e00-\u9fff]')
                        self.assertNotRegex(text, r'验证通过|修复成功|模型已|validation/|def test_')
                    guides.append(guide)
        self.assertEqual(len({g['testing'] for g in guides}), 9)
        self.assertEqual(len({g['repair'] for g in guides}), 9)

    def test_guides_distinguish_similar_failures_in_each_suite(self):
        for case_id, testing, repair in (
            ('age_threshold', '18', '18'),
            ('take_first', '列表', '长度'),
            ('sum_inclusive', '求和', '上限'),
            ('pilot_null_type', 'None', '空字符串'),
            ('null_preserve_falsy', '0', 'None'),
            ('null_strict_count', 'True', 'TypeError'),
            ('pilot_exception', '7', '默认值'),
            ('exception_propagate', 'ValueError', 'KeyError'),
            ('exception_translate', 'InvalidRecordId', '__cause__'),
        ):
            with self.subTest(case_id=case_id):
                guide = explanations.case_guide(case_id)
                self.assertIn(testing, guide['testing'])
                self.assertIn(repair, guide['repair'])

    def test_feedback_and_v2_tasks_do_not_inherit_a_parent_guide(self):
        for key in ('age_threshold-coverage-child', 'dateutil_relativedelta___add'):
            with self.assertRaises(KeyError):
                explanations.case_guide(key)


class ExplanationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=ExperimentData(Path(__file__).resolve().parents[1])

    def test_all_frozen_tasks_have_checked_chinese_guides(self):
        self.assertEqual(set(TASK_GUIDES),set(self.data.tasks))
        for guide in TASK_GUIDES.values():
            self.assertTrue(all(guide))

    def test_hour_zero_explanation_does_not_change_original_response(self):
        detail=self.data.detail('007d44248ba3f62f4da61ead5e3ba954')
        before=copy.deepcopy(detail['saved_model_responses'])
        guide=explain(detail)
        self.assertIn('0点',guide['expected_behavior'])
        self.assertIn('64 项跳过',guide['conclusion'])
        self.assertNotIn('完整技术验证',guide['conclusion'])
        self.assertIn('正确参考版本',guide['generation'][0]['validation'])
        self.assertIn('1个',guide['generation'][0]['output'])
        self.assertIn('if value is not None',guide['repair'][0]['change'])
        self.assertEqual(before,detail['saved_model_responses'])
        self.assertIn('不是模型原文',guide['notice'])

    def test_rejected_patch_is_explained_as_failure_even_when_tests_pass(self):
        detail=self.data.detail('af0ef4975a4f736274587bce689b1458')
        guide=explain(detail)
        self.assertIn('不能算修复成功',guide['conclusion'])
        self.assertIn('漏掉',guide['repair'][-1]['semantic'])
        self.assertIn('0',guide['repair'][-1]['semantic'])

    def test_baseline_missing_reply_and_no_repair_attempt_remain_honest(self):
        for status in ('baseline_survives','generation_failed','repair_not_reproducible'):
            record=next(r for r in self.data.rows if r['status']==status)
            detail=self.data.detail(record['slot_id'])
            guide=explain(detail)
            if status=='baseline_survives':
                self.assertIn('没有调用模型',guide['conclusion'])
                self.assertEqual(guide['generation'],[])
            elif status=='generation_failed':
                self.assertIn('未完成',guide['conclusion'])
            else:
                self.assertEqual(guide['repair'],[])
                self.assertIn('没有请求模型修复',guide['conclusion'])
