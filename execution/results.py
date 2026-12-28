"""Conservative conversion of bounded pytest JUnit evidence to TestRun."""
from dataclasses import InitVar, dataclass
from functools import partial
import re
import xml.etree.ElementTree as ET
from execution.upstream_skips import reviewed_skips
from workflow.state import Failure, FailureKind, TestRun

_SKIPS_CHECKED = object()


@dataclass(frozen=True, kw_only=True)
class _ReviewedUpstreamRun(TestRun):
    """In-memory evidence only. Rebuilding TestRun from counters drops approval."""
    # A required init-only argument prevents dataclasses.replace from copying
    # an approval onto different evidence. It is absent from serialized reports.
    reviewed_skips: InitVar[object]

    def __post_init__(self, reviewed_skips):
        super().__post_init__()
        if not self.skipped or reviewed_skips is not _SKIPS_CHECKED:
            raise ValueError('reviewed node evidence required')

    @property
    def has_unapproved_skips(self) -> bool:
        return False


def _assertion_failure(failure: ET.Element) -> bool:
    """Follow pytest's exception summary, never an assert statement in a traceback."""
    kind = failure.get('type', '')
    message = failure.get('message', '').lstrip()
    if kind in ('AssertionError', 'builtins.AssertionError'):
        return True
    if kind not in ('', 'Failed', '_pytest.outcomes.Failed'):
        return False
    if not kind and (message.startswith('assert ') or re.match(r'^(?:builtins\.)?AssertionError(?::|$)', message)):
        return True
    return message.startswith('Failed: DID NOT RAISE ') and 'pytest.raises' in ''.join(failure.itertext())


def classify_result(run_id: str, digest: str, exit_code: int, junit: bytes,
                    *, timed_out: bool = False, artifacts: tuple[str, ...] = (),
                    image_id: str = '', manifest=(), test_targets=()) -> TestRun:
    passed = failed = errors = skipped = 0
    kind = None
    make_run = TestRun
    message = 'Run did not verify; inspect sanitized evidence'
    if timed_out:
        kind = FailureKind.TIMEOUT
    elif exit_code in (125, 126, 127, 137):
        kind = FailureKind.ENVIRONMENT
    else:
        try:
            if len(junit) > 2_000_000 or b'<!DOCTYPE' in junit.upper() or b'<!ENTITY' in junit.upper():
                raise ValueError('unsafe XML')
            root = ET.fromstring(junit)
            if root.tag not in {'testsuite', 'testsuites'}:
                raise ValueError('not JUnit')
            assertions_only = True
            for case in root.iter('testcase'):
                if sum(child.tag in {'skipped', 'error', 'failure'} for child in case) > 1:
                    raise ValueError('conflicting test outcomes')
                if case.find('error') is not None:
                    errors += 1
                elif case.find('failure') is not None:
                    failed += 1
                    assertions_only &= all(_assertion_failure(f) for f in case.findall('failure'))
                elif case.find('skipped') is not None:
                    skipped += 1
                else:
                    passed += 1
            if 'skipped' in root.attrib and int(root.attrib['skipped']) != skipped:
                raise ValueError('inconsistent skipped count')
            for suite in root.findall('.//testsuite'):
                if suite.find('testsuite') is not None:
                    raise ValueError('nested suites are not emitted by the pytest runner')
                if 'skipped' in suite.attrib and int(suite.attrib['skipped']) != sum(
                        case.find('skipped') is not None for case in suite.iter('testcase')):
                    raise ValueError('inconsistent suite skipped count')
            approved = skipped and reviewed_skips(root, image_id, manifest, test_targets)
            if approved:
                make_run = partial(_ReviewedUpstreamRun, reviewed_skips=_SKIPS_CHECKED)
            if exit_code == 2 or errors:
                kind = FailureKind.TEST_COLLECTION
            elif skipped and not approved:
                kind = FailureKind.ENVIRONMENT
                message = 'Required tests were skipped; inspect the JUnit report before verification'
            elif failed:
                kind = FailureKind.TEST_ASSERTION if assertions_only and exit_code == 1 else FailureKind.ENVIRONMENT
            elif exit_code or not passed:
                kind = FailureKind.ENVIRONMENT
        except (ET.ParseError, ValueError):
            kind = FailureKind.INVALID_OUTPUT if exit_code == 0 else FailureKind.ENVIRONMENT
    if kind:
        return make_run(run_id, digest, exit_code or 1, passed, failed, errors, skipped,
                        Failure(kind, message, artifacts), artifacts)
    return make_run(run_id, digest, 0, passed, failed, errors, skipped, artifacts=artifacts)
