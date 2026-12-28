"""Directed rerun must not replace a formal record or expose evaluator inputs."""
import ast
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.recheck import (EXTRA, IDS, attach_evaluator, historical_rows,
                                 validate_controls)
from scripts.recheck_p08d4 import SavedClient, check_attempt, checked_config, next_replay
from scripts import recheck_p08d4
from models.adapter import Config
from scripts.audit_p08d4 import audit, check_pair, classify_stop, history, load_receipt, snapshot, subject
from scripts.collect_p08d4 import inspect_patch, reconstruct_messages, review_difference
from workflow.state import GenerateInput, Policy, Repository
from experiments.context import build_messages, SCOPED_GENERATION_SYSTEM
from experiments.runner import run_experiment
from experiments.recheck_prompts import GUIDANCE, SCOPE


class RecheckInputs(unittest.TestCase):
    def test_frozen_unresolved_inventory(self):
        rows = historical_rows()
        self.assertEqual(tuple(rows), IDS)
        self.assertEqual(len(set(IDS)), 11)
        self.assertTrue(all(len(items) == 9 for items in rows.values()))
        counts = Counter(r['status'] for items in rows.values() for r in items)
        self.assertEqual(counts, {'generation_failed': 38, 'invalid_test_oracle': 33,
                                  'generation_execution_failed': 9, 'repair_not_reproducible': 18,
                                  'verified': 1})

    def test_private_files_only_in_new_validation(self):
        old = {'holdout_tests': {'tests/p08_holdout/test_old.py': 'original'}}
        for name in IDS:
            case = {'id': name, 'original_tests': {}}
            augmented = attach_evaluator({'case': case, 'validation': old})
            self.assertIs(augmented['case'], case)
            self.assertEqual(case['original_tests'], {})
            tests = augmented['validation']['holdout_tests']
            self.assertEqual(len(tests), 2)
            self.assertNotIn(EXTRA, old['holdout_tests'])
            self.assertTrue(any(isinstance(n, ast.Assert) for n in ast.walk(ast.parse(tests[EXTRA]))))
            with self.assertRaises(ValueError):
                attach_evaluator(augmented)
        with self.assertRaises(ValueError):
            attach_evaluator({'case': {'id': '../unknown'}, 'validation': old})

    def test_no_start_without_matching_double_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises((ValueError, FileNotFoundError)):
                validate_controls(Path(tmp), {IDS[0]: {}})

    def test_guidance_bound_to_selected_tasks_and_absent_from_ordinary_requests(self):
        self.assertEqual(set(GUIDANCE), set(IDS))
        for name in IDS:
            repo = Repository(name, 'revision', ('m.py',), ('tests/test_m.py',))
            request = GenerateInput('slot', repo, Policy(), ('public rule',), (('m.py', 'def f(): return 1'),))
            args = (request, request.requirements, ('m.py', 'f'), (), SCOPED_GENERATION_SYSTEM)
            ordinary, original = build_messages(*args)
            prompts, audit = build_messages(*args, recheck_attempt=1)
            payload = json.loads(prompts[1]['content'])
            self.assertNotIn('usage_notes', json.loads(ordinary[1]['content']))
            self.assertEqual(payload['usage_notes'], GUIDANCE[name])
            self.assertEqual(payload['output_template']['base_revision'], repo.revision)
            self.assertNotEqual(audit['version'], original['version'])
            self.assertNotIn('p08_holdout', json.dumps(prompts))
            self.assertLessEqual(audit['characters'], 16000)

    def test_no_unapproved_method_or_missing_project_information(self):
        for group, info in (('B2', (object(),)), ('B1', ())):
            with self.assertRaises(ValueError):
                run_experiment({'id': IDS[0]}, {}, group=group, scope=SCOPE, project_info=info,
                               client=None, image_id='fixture', artifact_root=None)

    def test_example_filename_avoids_pytest_module_collision_in_other_folders(self):
        repo = Repository(IDS[6], 'rev', ('m.py',),
                          ('tests/test_regression.py', 'tests/other/test_regression_2.py'))
        request = GenerateInput('id', repo, Policy(), ('behavior',), (('m.py', 'def f(): return 0'),))
        messages, _ = build_messages(request, request.requirements, ('m.py', 'f'), (),
                                     SCOPED_GENERATION_SYSTEM, recheck_attempt=1)
        name = json.loads(messages[1]['content'])['output_template']['files'][0]['path']
        self.assertEqual(name, 'tests/generated/test_regression_3.py')

    def test_only_selected_supplements_receive_additional_api_guidance(self):
        for name, detail in ((IDS[7], 'EVERY'), (IDS[10], 'timedelta')):
            repo = Repository(name, 'rev', ('m.py',), ('tests/test_m.py',))
            request = GenerateInput('id', repo, Policy(), ('behavior',), (('m.py', 'def f(): return 0'),))
            args = (request, request.requirements, ('m.py', 'f'), (), SCOPED_GENERATION_SYSTEM)
            original, _ = build_messages(*args, recheck_attempt=1)
            supplement, _ = build_messages(*args, recheck_attempt=2)
            self.assertNotIn(detail, json.loads(original[1]['content'])['usage_notes'])
            self.assertIn(detail, json.loads(supplement[1]['content'])['usage_notes'])
            self.assertNotIn('p08_holdout', json.dumps(supplement))


class RecheckCalls(unittest.TestCase):
    def test_offline_recovery_keeps_the_original_and_rejects_an_assertion_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = IDS[7]
            self.assertEqual(next_replay(root, name, 2, False), root / 'replay-2')
            previous = root / 'replay-2/08'
            previous.mkdir(parents=True)
            saved = dict(case_id=name, group='B1', scope=SCOPE, status='generated_execution_failed')
            (previous / 'experiment.json').write_text(json.dumps(saved))
            path = previous / 'run.json'
            path.write_text(json.dumps(dict(exit_code=1)))
            with self.assertRaises(ValueError):
                next_replay(root, name, 2, True)
            path.write_text(json.dumps(dict(exit_code=125)))
            with self.assertRaises(ValueError):
                next_replay(root, name, 2, False)
            self.assertEqual(next_replay(root, name, 2, True), root / 'replay-2-extra-1')
            self.assertTrue(path.exists())
            (previous / 'experiment.json').write_text(json.dumps(dict(saved, status='verified')))
            with self.assertRaises(ValueError):
                next_replay(root, name, 2, True)

    def test_saved_cli_replays_an_approved_pair_without_local_credentials(self):
        name = IDS[0]
        final = {'snapshot_digest': 'saved'}
        old = dict(number=2, generation={'task_id':'old'}, repair={'task_id':'old'},
                   stages={'repair_independent_validation': final})
        def execute(task, client, folder, attempt):
            self.assertEqual(attempt, 2)
            self.assertEqual(client.candidates, [old['generation'], old['repair']])
            client.candidates.clear()
            return dict(status='verified', elapsed_seconds=0, repair={'independent_validation': {'run': final}})
        with (patch('sys.argv', ['recheck', '--saved', '--tasks', name]),
              patch.object(recheck_p08d4, 'load_inputs', return_value={name: {}}),
              patch('scripts.audit_p08d4.load_receipt', return_value={'cases': {name: {'attempts': [old]}}}),
              patch.object(recheck_p08d4, 'execute', side_effect=execute),
              patch.object(Config, 'from_env', side_effect=AssertionError('no model in offline replay')),
              patch('builtins.print')):
            self.assertEqual(recheck_p08d4.main(), 0)

    def test_endpoint_and_model_are_bound(self):
        with self.assertRaises(ValueError):
            checked_config(Config('https://example.org/v1', 'other', 'test-key'))
        safe = checked_config(Config('https://api.llm.ustc.edu.cn/v1', 'other', 'test-key'))
        self.assertEqual(safe.model, 'deepseek-flash')

    def test_numbered_rechecks_require_an_actual_previous_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = IDS[0]
            check_attempt(root, name, 1)
            for attempt in (0, 2, 4):
                with self.assertRaises((ValueError, FileNotFoundError)):
                    check_attempt(root, name, attempt)
            previous = root / 'attempt-1/01/experiment.json'
            previous.parent.mkdir(parents=True)
            old = dict(case_id=name, group='B1', scope=SCOPE, status='verified')
            previous.write_text(json.dumps(old))
            for attempt in (1, 2):
                with self.assertRaises(ValueError):
                    check_attempt(root, name, attempt)
            previous.write_text(json.dumps(dict(old, status='invalid_test_oracle')))
            check_attempt(root, name, 2)

    def test_replay_only_rebinds_fresh_run_ids(self):
        candidate = dict(task_id='old', base_revision='same', files=[], rationale='fixed')
        client = SavedClient([candidate])
        def messages(rev):
            return [{}, {'content': json.dumps(dict(task_id='new', base_revision=rev))}]
        result = client.complete(messages('same'))
        self.assertEqual(json.loads(result.content), dict(candidate, task_id='new'))
        self.assertEqual(candidate['task_id'], 'old')
        self.assertIsNone(result.usage)
        with self.assertRaises(ValueError):
            SavedClient([candidate]).complete(messages('different'))


class RecheckEvidence(unittest.TestCase):
    def test_historical_prompt_reconstruction_never_erases_first_filename_collision(self):
        case = dict(id=IDS[6], sources={'m.py': 'def f(): return 0'},
                    original_tests={'tests/test_regression.py': 'def test_f(): assert f() == 0'},
                    target=('m.py', 'f'), requirements=['test requirement'])
        saved = dict(rounds=[{'task_id': 'generation'}], input_revision='initial', repair=None)
        for n, filename in ((1, 'test_regression.py'), (2, 'test_regression_2.py')):
            messages, = reconstruct_messages(case, (), saved, n, {})
            shape = json.loads(messages[1]['content'])['output_template']
            self.assertEqual(shape['files'][0]['path'], 'tests/generated/' + filename)

    def test_review_is_specific_to_the_two_inspected_edits(self):
        original = 'except (TypeError, IndexError):'
        accepted = 'except (IndexError, TypeError):'
        self.assertEqual(review_difference(IDS[7], original, accepted), 'exception_order')
        self.assertEqual(review_difference(IDS[7], original, original), 'reference_bytes')
        for wrong in (accepted + ' pass', 'except (IndexError, ValueError):', 'except Exception:'):
            self.assertEqual(review_difference(IDS[7], original, wrong), 'unreviewed')
        self.assertEqual(review_difference(IDS[1], original, accepted), 'unreviewed')

    def test_interrupted_diagnostic_refuses_real_test_failure(self):
        task = {'case': {'id': IDS[6]}}
        invalid = dict(status='invalid_test_oracle', rounds=[dict(reference={'run': {'exit_code': 1}})])
        task.update(validation={'reference_sources': {}})
        with patch.object(recheck_p08d4, 'saved_report', return_value=invalid), self.assertRaises(ValueError):
            recheck_p08d4.repeat_interrupted_stage(task, 1)

    def test_replay_must_bind_new_runs_to_original_inputs_and_counts(self):
        sample = dict(run_id='old', snapshot_digest='a'*64, passed=1, failed=0, errors=0,
                      skipped=0, exit_code=0, kind=None, targets_sha256='t')
        repeat = dict(sample, run_id='new')
        check_pair(sample, repeat)
        for bad in (sample, dict(repeat, passed=2), dict(repeat, snapshot_digest='b'*64)):
            with self.assertRaises(ValueError):
                check_pair(sample, bad)

    def test_oracle_stop_does_not_blame_test_assertions_without_evidence(self):
        for kind, expected in [('environment', 'reference_unavailable'),
                               ('test_collection', 'reference_collection'),
                               ('test_assertion', 'reference_assertion')]:
            note = classify_stop('invalid_test_oracle', {'reference-1': dict(kind=kind)})
            self.assertEqual(note, expected)
        self.assertEqual(classify_stop('repair_patch_execution_failed', {'visible_run': {'exit_code': 125}}),
                         'visible_unavailable')
        self.assertEqual(classify_stop('repair_patch_execution_failed', {'visible_run': {'exit_code': 1}}),
                         'repair_patch_execution_failed')

    def test_patch_must_reconstruct_exactly_and_report_reference_difference(self):
        case = {'sources': {'m.py': 'def f(): return 0', 'n.py': 'X = 0'}, 'target': ('m.py', 'f')}
        code = 'def f(): return 1'
        updated = {'m.py': code, 'n.py': 'X = 0'}
        change = dict(path='m.py', qualified_name='f', content=code)
        task = dict(case=case, validation={'reference_sources': updated})
        proof = inspect_patch(task, change, updated)
        self.assertTrue(proof['same_bytes'] and proof['same_ast'])
        with self.assertRaises(ValueError):
            inspect_patch(task, change, {**updated, 'n.py': 'X = 1'})
        proof = inspect_patch(task, dict(change, content=code + '0'), {**updated, 'm.py': code + '0'})
        self.assertFalse(proof['same_bytes'] or proof['same_ast'])

    def test_history_keeps_missing_responses_distinct_from_known_causes(self):
        totals = Counter()
        for stats in history().values():
            totals.update(stats['generation'])
        self.assertEqual(totals, {'missing_fields': 19, 'reused_test_path': 2,
                                  'no_parsed_response': 16, 'timeout': 1})

    def test_snapshot_binds_public_and_extra_test_inventory_separately(self):
        case = subject(IDS[0])
        baseline = snapshot(case, 'mutant')
        self.assertNotEqual(baseline, snapshot(case, 'reference'))
        self.assertNotEqual(baseline, snapshot(case, 'mutant', extra=True))
        self.assertNotEqual(baseline, snapshot(case, 'mutant', generated={'tests/generated/test_t.py': 'a'*64}))
        self.assertNotEqual(baseline, snapshot(case, 'mutant', patch='f'*64))


class PortableReceipt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = load_receipt()

    def test_sample_and_attempt_denominators(self):
        summary = self.record['summary']
        self.assertEqual((summary['primary_attempts'], summary['primary_verified']), (11, 7))
        self.assertEqual((summary['supplement_attempts'], summary['supplement_verified']), (5, 4))
        self.assertEqual((summary['verified'], summary['reviewed'], summary['replayed']), (11, 11, 11))
        self.assertEqual((summary['generation_calls'], summary['repair_calls']), (16, 12))
        self.assertEqual((summary['prompt_tokens'], summary['completion_tokens']), (59827, 10199))
        self.assertEqual(summary['total_tokens'], 70026)
        self.assertEqual(summary.get('unknown_usage', 0), 0)
        self.assertEqual(summary['reference_bytes'], 9)
        self.assertEqual(summary['repair_independent_validation_passed'], 9554)
        self.assertEqual(summary['repair_independent_validation_skipped'], 289)
        self.assertEqual(summary['offline_stages'], 110)
        self.assertEqual(len(self.record['diagnostics']), 2)
        self.assertEqual({x['case'] for x in self.record['diagnostics']}, {IDS[0], IDS[6]})

    def test_corrupted_candidate_and_reused_run_rejected(self):
        data = deepcopy(self.record)
        data['cases'][IDS[0]]['attempts'][0]['generation']['files'][0]['content'] += '# changed'
        with self.assertRaises(ValueError):
            audit(data)
        data = deepcopy(self.record)
        case = data['cases'][IDS[0]]
        case['replay']['stages']['visible_run']['run_id'] = case['attempts'][-1]['stages']['visible_run']['run_id']
        with self.assertRaises(ValueError):
            audit(data)

    def test_no_private_material_in_shared_replies_or_local_artifact_paths(self):
        text = json.dumps(self.record)
        for key in ('api_key', 'USTC_LLM_', 'artifact_directory', 'reference_sources', 'holdout_tests'):
            self.assertNotIn(key, text)
        for row in self.record['cases'].values():
            for attempt in row['attempts']:
                for stage in ('generation', 'repair'):
                    self.assertNotIn('p08_holdout', json.dumps(attempt.get(stage)))
            self.assertTrue(all(not r['calls'] for r in [*row['interrupted_replays'], row['replay']]))
