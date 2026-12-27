"""Use Docker to check that private tests distinguish good and tempting bad fixes."""
import argparse
import json
from pathlib import Path
import tempfile

from execution.docker_runner import run_tests
from repair.fixtures import PROJECT_ROOT, write_files
from workflow.state import FailureKind, Repository


def run_controls(loader, wrong, directory, *, require_assertions=False, extra=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image-id', required=True)
    args = parser.parse_args()
    cases, validation, manifest = loader()
    base = PROJECT_ROOT / 'artifacts' / directory
    base.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix='controls-', dir=base))
    report = {'image_id': args.image_id, 'fixture_manifest': manifest, 'checks': []}
    print(dest, flush=True)
    for case in cases:
        key = case['id']
        private = validation[key]
        tests = private['holdout_tests']
        controls = [('reference', private['reference_sources']),
                    ('defect', case['sources']), ('wrong_fix', {'app.py': wrong[key]})]
        if extra and key in extra:
            controls.extend((label, {'app.py': code}) for label, code in extra[key].items())
        for label, sources in controls:
            with tempfile.TemporaryDirectory(prefix='autotest-control-') as folder:
                root = Path(folder)
                write_files(root, {**sources, **tests})
                repo = Repository(key, label, tuple(sources), tuple(tests))
                result = run_tests(root, repo, image_id=args.image_id, artifact_root=dest)
            run = result.run
            # Never count a broken test environment as rejection of a bad patch.
            expected = run.successful if label == 'reference' else run.exit_code == 1 and run.failed > 0
            if require_assertions and label != 'reference':
                expected = expected and run.failure is not None and run.failure.kind == FailureKind.TEST_ASSERTION
            passes = expected and result.cleanup_ok and not run.errors and not run.skipped
            report['checks'].append({'case_id': key, 'input': label, 'as_expected': passes,
                                     'passed': run.passed, 'failed': run.failed, 'errors': run.errors,
                                     'skipped': run.skipped, 'snapshot_digest': run.snapshot_digest})
            print(key, label, run.passed, run.failed, passes, flush=True)
    (dest / 'summary.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return 0 if all(r['as_expected'] for r in report['checks']) else 1
