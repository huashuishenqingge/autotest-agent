"""Fixed P08A test inventory, with minimal synthetic parameterized JUnit examples."""
from dataclasses import asdict, replace
import unittest

from execution.results import classify_result
from workflow.journal import Journal
from workflow.state import (FailureKind, FileProposal, GenerateInput, GenerateOutput, Phase,
                            Policy, Repository, TestRun)

IMAGE = 'sha256:1756fbdd32c39afbdc437e6595f5b69e71128c75de260e02aaae73f709506dcf'
ORIGINAL = (
    ('tests/__init__.py', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'),
    ('tests/conftest.py', 'fda05ae06179331ed263b21e454e97b7384f668910844c1d81211b97c0ec6a7b'),
    ('tests/test_escape.py', '4ac2de8fdd11b4279e71285da66f15386d790a86c3ea2fccb3501204d90d17d6'),
    ('tests/test_exception_custom_html.py', 'bd869e9beff132d1ff0d579e84182432df6ea158d80167ea22446af68a7b36ce'),
    ('tests/test_ext_init.py', '3941481931cc334c5705066112946a4a6e1db248ab0f8d412aea89214080d523'),
    ('tests/test_leak.py', 'e80d04a136c6db39e749cb92517992e2c57e35937e7a9f37f9b6dcaaf9b9ed04'),
    ('tests/test_markupsafe.py', '964e8cff042d1c09ca857f30e385db45c1a9da4ac00afeda160fe3e6ebb0cb49'),
    ('tests/test_p08_working_copy_origin.py', 'f9d6876277d2e3da626eb10ae13a71d60cea3a13d1077acc919c6e82b49b19a5'),
)
TARGET = 'tests/generated/test_format.py'
MANIFEST = ORIGINAL + ((TARGET, '1' * 64),)
NATIVE = '<testcase classname="tests.generated.test_format" name="test_a[markupsafe._native-1]"/>'
OPTIONAL = ('<testcase classname="tests.generated.test_format" name="test_a[None-1]">'
            '<skipped type="pytest.skip" message="speedups unavailable"/></testcase>')


def result(body, *, image_id=IMAGE, manifest=MANIFEST, test_targets=(TARGET,), code=0):
    return classify_result('r', 'digest', code, f'<testsuite>{body}</testsuite>'.encode(),
                           image_id=image_id, manifest=manifest, test_targets=test_targets)


class ReviewedSkipsTests(unittest.TestCase):
    def test_only_reviewed_native_pair_can_pass_while_preserving_raw_counts(self):
        run = result(NATIVE + OPTIONAL)
        self.assertTrue(run.successful)
        self.assertEqual((run.passed, run.skipped), (1, 1))
        self.assertFalse(TestRun(**asdict(run)).successful)  # counts alone prove no exception

    def test_approval_requires_image_inventory_and_collected_targets(self):
        for kwargs in ({'image_id': 'sha256:' + '9'*64}, {'manifest': MANIFEST[1:]},
                       {'manifest': ORIGINAL}, {'test_targets': ()},
                       {'test_targets': ('tests/generated/test_other.py',)}):
            with self.subTest(kwargs=kwargs):
                run = result(NATIVE + OPTIONAL, **kwargs)
                self.assertFalse(run.successful)
                self.assertEqual(run.failure.kind, FailureKind.ENVIRONMENT)

    def test_copy_cannot_inherit_exception_after_evidence_changes(self):
        run = result(NATIVE + OPTIONAL)
        with self.assertRaises(ValueError):
            replace(run, run_id='other', snapshot_digest='new', skipped=99)
        with self.assertRaises(ValueError):
            replace(run, run_id='other', snapshot_digest='new', skipped=99, reviewed_skips=99)

    def test_journal_keeps_the_checked_result_and_records_the_skip(self):
        journal = Journal('task')
        repo = Repository('p', 'fixed', ('app.py',))
        journal.parsed(repo)
        journal.accept(GenerateInput('task', repo, Policy(), ('req',), (('app.py', 'x=1'),)),
                       GenerateOutput('task', 'fixed', (FileProposal(TARGET, 'def test_a(): pass'),)))
        journal.tested(TestRun('visible', 'digest', 0, 1, 0, 0))
        run = result(NATIVE + OPTIONAL)
        journal.repair_event('independent', run)
        hashes = {'app.py': 'a'*64}
        journal.verify_repair(asdict(run), visible_sources=hashes, independent_sources=hashes)
        self.assertEqual(journal.state.phase, Phase.VERIFIED)
        self.assertEqual(journal.events[-1]['independent_run']['skipped'], 1)

    def test_skipped_mandatory_parameter_and_duplicate_skip_do_not_borrow_a_pass(self):
        for extra in (OPTIONAL*2, OPTIONAL.replace('None-1', 'None-2'),
                      OPTIONAL.replace('None-1', 'markupsafe._native-1'),
                      OPTIONAL.replace('unavailable', 'disabled'), OPTIONAL.replace('pytest.skip', 'pytest.xfail'),
                      OPTIONAL.replace('test_format', 'test_other')):
            with self.subTest(extra=extra):
                self.assertFalse(result(NATIVE + extra).successful)

    def test_reviewed_skip_never_covers_an_uncollected_holdout_module(self):
        other = 'tests/p08_holdout/test_required.py'
        run = result(NATIVE + OPTIONAL, manifest=MANIFEST + ((other, '2'*64),),
                     test_targets=(TARGET, other))
        self.assertFalse(run.successful)

    def test_legacy_upstream_image_does_not_authorize_targeted_skips(self):
        old = 'sha256:7227650ec06570ea9a532bfb669d0888a4a92f7f179d2d442878f353b27ecd66'
        self.assertFalse(result(NATIVE + OPTIONAL, image_id=old).successful)

    def test_assertion_in_executed_native_branch_remains_detectable(self):
        failed = NATIVE.replace('/>', '><failure type="AssertionError"/></testcase>')
        self.assertEqual(result(failed + OPTIONAL, code=1).failure.kind, FailureKind.TEST_ASSERTION)
        self.assertEqual(result(failed + OPTIONAL*2, code=1).failure.kind, FailureKind.ENVIRONMENT)
