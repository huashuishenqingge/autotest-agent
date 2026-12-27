"""Offline unit checks for P08C-6. No model, Docker, or evidence writes."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from scripts import audit_p08c6 as audit
from scripts.audit_p08c1 import compare
from scripts.audit_p08c6 import verify_case
from workflow.case_catalog import ROOT, SUITES, read_record


class RegressionBatchTests(unittest.TestCase):
    def test_published_receipt_is_reproducible_without_a_model_or_docker(self):
        with patch('workflow.orchestrator.run_case') as execute, patch('models.adapter.ModelClient') as client:
            result = audit.summarize()
            self.assertEqual(result, read_record(audit.RECEIPT))
            self.assertEqual(len(result['cases']), 9)
            self.assertEqual([result['totals'][key] for key in audit.METRICS], [12, 64, 20, 76, 392, 468])
            self.assertEqual(result['totals']['calls'], 18)
            self.assertEqual(result['totals']['known_tokens'], 26670)
            execute.assert_not_called()
            client.assert_not_called()

    def test_replay_must_be_a_different_run_bound_to_the_live_parent(self):
        for field in ('replay_task_id', 'original_task_id'):
            def changed(path):
                data = read_record(path)
                if path == audit.RECEIPT:
                    item = data['replays']['age_threshold']
                    item[field] = (item['original_task_id'] if field == 'replay_task_id'
                                   else data['replays']['take_first']['original_task_id'])
                return data

            with self.subTest(field=field), patch.object(audit, 'read_record', side_effect=changed), \
                    self.assertRaises(ValueError):
                audit.summarize()

    def test_missing_parent_cannot_reduce_the_denominator(self):
        def missing(path):
            data = read_record(path)
            if path.name == 'p08c6-exception_handling.json':
                data['cases'].pop()
                data['web_tasks'].pop()
            return data

        with patch.object(audit, 'read_record', side_effect=missing), self.assertRaises(ValueError):
            audit.summarize()


class RegressionEvidenceTests(unittest.TestCase):
    def setUp(self):
        # A previous single-case run is a fixed test input, never a P08C-6 result.
        self.row, = read_record(ROOT / 'evidence/p08c5-web-real.json')['cases']
        cases, validation, _ = SUITES['null_type'][1]()
        self.case = next(c for c in cases if c['id'] == 'null_preserve_falsy')
        self.private = validation[self.case['id']]
        # Synthetic receipt for testing the verifier, not an actual replay.
        self.replay = compare(self.row, deepcopy(self.row))

    def verify(self):
        return verify_case('null_type', self.case, self.private, self.row, self.replay)

    def test_only_final_independent_run_counts_toward_the_total(self):
        result = self.verify()
        expected = dict(original=2, generated=9, failed_before=4, visible=11, holdout=19, final=30)
        self.assertEqual({k: result[k] for k in expected}, expected)

    def test_visible_and_independent_sources_must_match_the_patch(self):
        binding = self.row['events'][-1]['source_binding']
        binding['independent']['app.py'] = '0' * 64
        with self.assertRaises(ValueError):
            self.verify()
        binding['visible']['app.py'] = '0' * 64
        with self.assertRaises(ValueError):
            self.verify()

    def test_private_inventory_is_bound_to_the_snapshot(self):
        self.private['holdout_tests'].clear()
        with self.assertRaises(ValueError):
            self.verify()

    def test_candidate_reply_and_rendered_diff_must_describe_the_applied_files(self):
        attempt = self.row['repair']['attempts'][0]
        for payload, key in ((self.row['generation_candidate']['files'][0], 'content'),
                             (attempt['model_candidate']['files'][0], 'content'),
                             (attempt, 'patch_diff')):
            with self.subTest(key=key):
                saved = payload[key]
                payload[key] += '\n# unrelated change'
                with self.assertRaises(ValueError):
                    self.verify()
                payload[key] = saved

    def test_rolled_back_proposal_cannot_be_accepted_as_the_final_fix(self):
        self.row['repair']['attempts'][0]['rollback_ok'] = True
        with self.assertRaises(ValueError):
            self.verify()

    def test_one_missing_holdout_is_rejected_even_when_all_counters_agree(self):
        self.row['repair']['independent_validation']['run']['passed'] -= 1
        self.row['events'][-1]['independent_run']['passed'] -= 1
        self.replay['passed_failed']['independent'][0] -= 1
        with self.assertRaises(ValueError):
            self.verify()

    def test_final_event_must_identify_the_independent_run(self):
        visible = self.row['repair']['attempts'][-1]['visible_run']['run']
        self.row['events'][-1]['independent_run']['run_id'] = visible['run_id']
        with self.assertRaises(ValueError):
            self.verify()

    def test_green_run_with_skips_is_not_complete(self):
        self.row['reference']['run']['skipped'] = 1
        with self.assertRaises(ValueError):
            self.verify()

    def test_usage_must_reconcile_even_if_reported_twice(self):
        usage = self.row['generation_completion']['usage']
        usage['total_tokens'] += 1
        self.row['generation_transport_metadata']['usage'] = dict(usage)
        with self.assertRaises(ValueError):
            self.verify()

    def test_duplicate_execution_id_is_rejected_for_identical_snapshots(self):
        self.row['repair']['baseline']['run']['run_id'] = self.row['baseline']['run']['run_id']
        with self.assertRaises(ValueError):
            self.verify()

    def test_repair_must_reference_the_reproduced_failure(self):
        repair = self.row['repair']
        attempt = repair['attempts'][0]
        stale_id = repair['initial_failure']['run']['run_id']
        attempt['based_on_run_id'] = attempt['proposal']['based_on_run_id'] = stale_id
        with self.assertRaises(ValueError):
            self.verify()

    def test_environment_failure_is_not_a_repairable_assertion(self):
        self.row['generated_only']['run']['failure']['kind'] = 'environment'
        with self.assertRaises(ValueError):
            self.verify()

    def test_replay_identity_counts_and_individual_checks_are_required(self):
        for section, field, value in (
            (self.replay, 'independent_snapshot', '0' * 64),
            (self.replay['passed_failed'], 'reproduction', [11, 0]),
            (self.replay['checks'], 'same_tests', False),
        ):
            with self.subTest(field=field):
                saved = section[field]
                section[field] = value
                with self.assertRaises(ValueError):
                    self.verify()
                section[field] = saved

    def test_generation_and_repair_require_the_approved_model_and_prompts(self):
        attempt = self.row['repair']['attempts'][0]
        for stage, section, field, value in (
            ('generation', self.row['generation_completion'], 'model', 'replay-of-saved-workflow-proposal'),
            ('repair', attempt['completion'], 'model', 'another-model'),
            ('generation', self.row, 'generation_prompt_version', 'p04-generation-v2'),
            ('repair', attempt, 'prompt_version', 'p05-repair-v2'),
        ):
            with self.subTest(stage=stage, field=field):
                saved = section[field]
                section[field] = value
                with self.assertRaises(ValueError):
                    self.verify()
                section[field] = saved

    def test_missing_coverage_at_any_required_stage_is_rejected(self):
        coverage = self.row['coverage']
        for stage in ('baseline', 'full-before', 'repaired-visible'):
            with self.subTest(stage=stage):
                saved = coverage.pop(stage)
                with self.assertRaises(ValueError):
                    self.verify()
                coverage[stage] = saved
