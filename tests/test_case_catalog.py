"""Offline checks for the nine independent teaching cases."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from workflow import case_catalog as catalog


class CatalogTests(unittest.TestCase):
    def command(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                patch('workflow.orchestrator.run_case') as run, \
                patch('workflow.orchestrator.ModelClient') as model:
            self.assertEqual(catalog.main(list(args)), 0)
            run.assert_not_called()
            model.assert_not_called()
        return out.getvalue()

    def test_nine_final_parents_only(self):
        result = json.loads(self.command('--json'))
        rows = result['cases']
        self.assertEqual(len({c['case_id'] for c in rows}), 9)
        self.assertEqual(len({c['function'] for c in rows}), 9)
        self.assertEqual(len({c['task_id'] for c in rows}), 9)
        self.assertEqual(result['totals'], dict(cases=9, original=12, generated=76, holdout=392,
                                                failed_before=28, visible=88, final=480))
        for suite, total in [('boundary', 301), ('null_type', 89), ('exception_handling', 90)]:
            data = json.loads(self.command('--suite', suite, '--json'))
            self.assertEqual(data['cases'], [c for c in rows if c['suite'] == suite])
            self.assertEqual((data['totals']['cases'], data['totals']['final']), (3, total))
        for row in rows:
            self.assertTrue(row['requirements'])
            self.assertIn(row['function'], row['requirements'][0])
            self.assertNotIn('coverage-child', row['case_id'])
            for path in row['sources'].values():
                self.assertFalse(Path(path).is_absolute())
                self.assertTrue((catalog.ROOT / path).is_file(), path)

    def test_shared_pilots_use_the_new_private_inventory_and_counts(self):
        for key, total, extra in [('pilot_null_type', 28, 'validation/p08c2_string_subclass.py'),
                                  ('pilot_exception', 22, 'validation/p08c3_parse_count.py')]:
            data = json.loads(self.command('--case', key, '--json'))
            row, = data['cases']
            self.assertEqual(data['totals']['final'], total)
            self.assertEqual(row['sources']['supplement'], extra)
            self.assertEqual(row['sources']['fixture'], 'fixtures/p08a-controlled.json')
            self.assertNotIn('p08a-controlled-pilots', row['sources']['evidence'])
            self.assertIn('--case ' + key, self.command('--case', key))

    def test_no_raw_implementation_or_environment_is_exported(self):
        text = self.command('--json')
        for forbidden in ('reference_sources', 'holdout_tests', 'def test_', 'def is_adult(',
                          'artifact_directory', 'model_candidate', 'transport_metadata',
                          str(catalog.ROOT), 'api_key', 'original_tests', 'patch_diff'):
            self.assertNotIn(forbidden, text)

    def test_unknown_case_and_wrong_category_do_not_silently_fall_back(self):
        for args in (['--case', 'age_threshold-coverage-child'],
                     ['--suite', 'boundary', '--case', 'pilot_exception']):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                self.command(*args)

    def test_mismatched_evidence_is_rejected_even_for_unselected_case(self):
        real = catalog.read_record

        def changed(path):
            data = real(path)
            if path.name == 'p08c3-exception.json':
                data['cases'][-1]['repair']['final_sources'][0][1] += '\n# drift'
            return data

        with patch.object(catalog, 'read_record', side_effect=changed), self.assertRaises(ValueError):
            catalog.build_catalog(case_id='age_threshold')

    def test_duplicate_parent_stale_link_and_mixed_replay_are_rejected(self):
        real = catalog.read_record
        for part in ('duplicate', 'manifest', 'reproduction', 'replay', 'counts', 'task', 'stage'):
            def changed(path):
                data = real(path)
                if path.name == 'p08c2-null-type.json':
                    row = data['cases'][0]
                    if part == 'duplicate':
                        data['cases'].append(row)
                    if part == 'manifest':
                        data['fixture_manifest'] = {}
                    if part == 'reproduction':
                        row['repair']['attempts'][0]['based_on_run_id'] = 'stale'
                    if part == 'stage':
                        row['reference']['run']['snapshot_digest'] = 'bad'
                if path.name == 'p08c2-verification.json':
                    item = data['replay'][0]
                    if part == 'replay':
                        item['independent_snapshot'] = 'bad'
                    if part == 'counts':
                        item['passed_failed']['visible'][0] += 1
                    if part == 'task':
                        item['original_task_id'] = 'different'
                return data

            with self.subTest(part=part), patch.object(catalog, 'read_record', side_effect=changed), \
                    self.assertRaises(ValueError):
                catalog.build_catalog()

    def test_published_catalog_matches_source(self):
        self.assertEqual(catalog.build_catalog(), catalog.read_record(catalog.PUBLISHED))
        self.assertIn('9', self.command('--check'))

    def test_incomplete_replay_or_inconsistent_execution_metadata_is_rejected(self):
        real = catalog.read_record
        for part in ('missing_reason', 'duplicate_source', 'wrong_hash', 'empty_checks', 'revision',
                     'wrong_snapshot', 'wrong_event', 'model_object', 'image', 'private_task_id'):
            def changed(path):
                data = real(path)
                if path.name == 'p06-real-workflow.json':
                    row = data['cases'][0]
                    fix = row['repair']
                    attempt = fix['attempts'][0]
                    files = attempt['proposal']['files']
                    if part == 'missing_reason':
                        del row['generation']['rationale']
                    if part == 'duplicate_source':
                        files.append(files[0])
                    if part == 'wrong_hash':
                        files[0]['expected_sha256'] = '0' * 64
                    if part == 'revision':
                        for item in (fix, row['generation'], attempt['proposal']):
                            item['base_revision'] = 'stale'
                    if part == 'wrong_snapshot':
                        attempt['input_digest'] = '0' * 64
                    if part == 'wrong_event':
                        row['events'][-1]['independent_run']['passed'] = 0
                    if part == 'model_object':
                        row['generation_completion']['model'] = {'nested': 'private'}
                    if part == 'image':
                        data['measurement_image_id'] = '/local/path'
                    if part == 'private_task_id':
                        for item in (row, fix, row['generation'], attempt['proposal'], row['events'][-1]):
                            item['task_id'] = '/local/path'
                if path.name == 'p08c1-replay.json':
                    for row in data['cases']:
                        if part == 'empty_checks':
                            row['checks'] = {}
                        if part == 'image':
                            row['image_id'] = '/local/path'
                return data

            with self.subTest(part=part), patch.object(catalog, 'read_record', side_effect=changed), \
                    self.assertRaises(ValueError):
                catalog.build_catalog()

    def test_document_and_catalog_show_the_same_counts(self):
        doc = (catalog.ROOT / 'specs/P08C-4-九个独立案例.md').read_text(encoding='utf-8')
        for row in catalog.build_catalog()['cases']:
            counts = row['counts']
            fields = ('original', 'generated', 'failed_before', 'visible', 'holdout', 'final')
            line = '|`' + row['case_id'] + '`|' + '|'.join(str(counts[k]) for k in fields) + '|'
            self.assertEqual(doc.splitlines().count(line), 1)

    def test_cli_omits_local_paths_on_missing_input(self):
        with patch.object(catalog, 'read_record', side_effect=OSError('/private/input.json')), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            catalog.main(['--json'])
        self.assertNotIn('/private/input.json', err.getvalue())


if __name__ == '__main__':
    unittest.main()
