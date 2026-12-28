"""Portable validation, independent of Docker and ignored execution directories."""
import copy
import unittest

from web import project_receipt as audit


class AcceptanceRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = audit.subjects()
        cls.name, cls.case = next(iter(cls.examples.items()))

    def test_index_keeps_private_validation_out_of_public_metadata(self):
        self.assertEqual(len(self.examples), 30)
        self.assertEqual(self.case['task']['id'], self.name)
        self.assertEqual(len(self.case['holdout']), 1)
        self.assertNotIn('holdout_tests', self.case['task'])

    def test_invocation_snapshots_pin_tests_and_holdout_separately(self):
        files = {'tests/generated/test_sample.py': 'a'*64}
        changed = {'tests/generated/test_other.py': 'b'*64}
        def digest(stage, generated=files, source='d'*64):
            return audit.snapshot(self.case, stage, generated, source)
        self.assertEqual(digest('baseline'), digest('repair-baseline', changed))
        self.assertEqual(digest('round-1'), digest('generated-only'))
        self.assertEqual(digest('round-1'), digest('reproduction'))
        self.assertEqual(digest('round-1'), digest('after-rollback'))
        self.assertNotEqual(digest('regression'), digest('after-rollback'))
        self.assertNotEqual(digest('reference-1'), digest('round-1'))
        self.assertNotEqual(digest('baseline'), digest('reference-baseline'))
        self.assertNotEqual(digest('visible'), digest('independent'))
        self.assertNotEqual(digest('visible'), digest('visible', changed))
        self.assertNotEqual(digest('independent'), digest('independent', source='e'*64))
        with self.assertRaises(ValueError):
            digest('unexpected')

    def test_portable_check_rejects_empty_or_unverified_sets(self):
        with self.assertRaises(ValueError):
            audit.check_records([], self.examples)
        with self.assertRaises(ValueError):
            audit.check_records([{'job': {'case_id': 'other'}, 'proof': {}}], self.examples, partial=True)

    def test_rechecks_only_cover_missing_execution_results(self):
        def eligible(code, kind, passed=0, failed=0):
            stage = dict(exit_code=code, failure_kind=kind, passed=passed, failed=failed, skipped=0, errors=0)
            return audit.interrupted(dict(status='failed', result={'stages': [stage]}))
        self.assertTrue(eligible(125, 'environment'))
        self.assertTrue(eligible(124, 'timeout'))
        self.assertFalse(eligible(1, 'environment', 630, 5))
        self.assertFalse(eligible(1, 'test_assertion', 0, 2))
        self.assertFalse(eligible(2, 'test_collection'))
        self.assertFalse(eligible(0, None, 3))
        self.assertFalse(audit.interrupted(dict(status='failed', result={'stages': []})))


class PublishedReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = audit.load_receipt()
        cls.cases = audit.subjects()

    def test_five_projects_thirty_rows_and_isolated_ids(self):
        rows = self.record['records']
        self.assertEqual(len(rows), 30)
        self.assertEqual(len({r['job']['id'] for r in rows}), 30)
        self.assertEqual(self.record['summary'], audit.check_records(rows, self.cases))
        self.assertEqual(sum(self.record['summary']['statuses'].values()), 30)
        audit.check_rechecks(self.record, self.cases)
        self.assertEqual(len(self.record['rechecks']), sum(audit.interrupted(r['job']) for r in rows))
        fake = copy.deepcopy(self.record)
        fake['rechecks'].append(rows[0])
        with self.assertRaises(ValueError):
            audit.check_rechecks(fake, self.cases)

    def test_tampering_is_rejected_even_if_summary_is_not_used(self):
        verified = next(r for r in self.record['records'] if r['job']['status'] == 'succeeded')
        for mutate in (
                lambda r: r['job']['result'].update(semantic='confirmed'),
                lambda r: r['job']['result']['project'].update(commit='0'*40),
                lambda r: r['job']['result']['stages'][-1].update(failed=1),
                lambda r: r['job']['result']['stages'][-1].update(passed=0),
                lambda r: r['job']['result']['tests'][0].update(content='replacement'),
                lambda r: r['job']['result'].update(origin='historical'),
                lambda r: r['job']['result'].update(artifact_directory='sensitive'),
                lambda r: r['job']['result']['calls'][0]['usage'].update(extra='private'),
                lambda r: r['job']['result']['tests'][0].update(extra='private'),
                lambda r: r['job']['result']['stages'][0].update(extra='private'),
                lambda r: r['job']['result']['coverage'].update(extra='private'),
                lambda r: r['proof']['stages'][-1].update(snapshot='0'*64),
                lambda r: r['proof']['comparisons'][0].update(matched=False),
                lambda r: r['proof'].update(source_after_sha256='0'*64),
                lambda r: r['proof'].update(rollback_ok=True),
                lambda r: r['job']['result']['calls'][0].update(model='another'),
                lambda r: r['job']['result'].update(patch_diff='')):
            row = copy.deepcopy(verified)
            mutate(row)
            row['proof']['download_sha256'] = audit.canonical_digest(row['job'])
            with self.assertRaises(ValueError):
                audit.check_records([row], self.cases, partial=True)
        with self.assertRaises(ValueError):
            audit.check_records([verified, verified], self.cases, partial=True)
        with self.assertRaises(ValueError):
            audit.check_records([verified], self.cases)

    def test_failed_candidates_have_a_distinct_successful_rollback(self):
        for r in self.record['records'] + self.record['rechecks']:
            job = r['job']
            if job['status'] == 'failed' and job['result']['patch_diff']:
                self.assertIs(r['proof']['rollback_ok'], True)
                changed = copy.deepcopy(r)
                changed['proof']['rollback_ok'] = False
                with self.assertRaisesRegex(ValueError, 'rollback'):
                    audit.check_records([changed], self.cases, partial=True)
            else:
                self.assertIsNone(r['proof']['rollback_ok'])

    def test_supplementary_notes_are_bound_to_the_original_successful_patch(self):
        from web.project_archive import load_archive
        expected = {'dateutil_relativedelta__fix': '0.0', 'v2_dateutil_rrulebase_xafter': '60 组'}
        archive = load_archive()
        notes = {key: item['observation'] for key, item in archive.index.items() if 'observation' in item}
        self.assertEqual(set(notes), set(expected))
        for key, text in expected.items():
            self.assertIn(text, notes[key])
            self.assertNotIn('observation', archive.by_id[archive.index[key]['id']]['result'])
        modified = copy.deepcopy(self.record)
        target = next(r for r in modified['records'] if r['job']['case_id'] in expected)
        target['proof']['source_after_sha256'] = 'd'*64
        with self.assertRaises(ValueError):
            audit.observation_notes(modified)
