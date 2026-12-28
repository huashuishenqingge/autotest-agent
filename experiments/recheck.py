"""P08D-4 only. Immutable task selection and blinded, separate evaluator controls."""
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile

from agents.repairer import context_digest
from execution.docker_runner import run_tests
from execution.results import classify_result
from experiments.formal_tasks_v2 import load_formal_tasks
from experiments.functions import replace_function
from experiments.runner import _write_support
from experiments.runtime_v2 import IMAGE, expected_runtime, validate_runtime
from repair.fixtures import PROJECT_ROOT, write_files
from web.experiments import dataset
from workflow.state import Repository

IDS = (
    'dateutil_relativedelta___eq',
    'itsdangerous_serializer_iter_unsigners',
    'markupsafe_markup_split',
    'v2_click_uuidparametertype_convert',
    'v3_click_textwrapper__handle_long_word',
    'v3_itsdangerous_signer_verify_signature',
    'v3_jinja_do_indent',
    'v4_dateutil_parsererror___str',
    'v5_itsdangerous_hmacalgorithm_get_signature',
    'v5_itsdangerous_signer_get_signature',
    'v6_dateutil_validate_fromutc_inputs',
)
EXTRA = 'tests/p08_holdout/test_d4_evaluator.py'
ARTIFACTS = PROJECT_ROOT / 'artifacts/p08d4'


def historical_rows():
    data = dataset()  # Checks portable receipts and recompiles the original metrics.
    resolved = {r['task_id'] for r in data.rows if data.semantic[r['slot_id']] == 'confirmed'}
    if set(data.tasks) - resolved != set(IDS):
        raise ValueError('Unresolved inventory changed')
    selected = {}
    for name in IDS:
        rows = [r for r in data.rows if r['task_id'] == name and r['group'] != 'B0']
        if Counter((r['group'], r['repeat']) for r in rows) != {
                (g, n): 1 for g in ('B1', 'B2', 'A0') for n in range(1, 4)}:
            raise ValueError('Unexpected historical slots')
        selected[name] = rows
    return selected


def attach_evaluator(task):
    name = task['case']['id']
    previous = task['validation']['holdout_tests']
    if name not in IDS or EXTRA in previous:
        raise ValueError('Unexpected task or duplicate evaluator')
    path = PROJECT_ROOT / 'validation/p08d4' / (name + '.py')
    code = path.read_text(encoding='utf-8')
    ast.parse(code)
    return dict(task, validation=dict(task['validation'], holdout_tests={**previous, EXTRA: code}))


def load_inputs():
    validate_runtime(expected_runtime())
    selected = historical_rows()
    tasks = load_formal_tasks(PROJECT_ROOT / 'experiments/p08b-v2-tasks.json',
                              PROJECT_ROOT / 'validation/p08b-v2-evaluation.json',
                              catalog_path=PROJECT_ROOT / 'experiments/projects.json',
                              reference_root=PROJECT_ROOT / 'reference/p08',
                              resource_root=PROJECT_ROOT / 'artifacts/p08a/image/wheels')
    result = {t['case']['id']: attach_evaluator(t) for t in tasks if t['case']['id'] in selected}
    if set(result) != set(IDS):
        raise ValueError('Missing directed input')
    return result


def sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def rejected_source(case):
    """Reconstruct the historical false positive from its receipt-bound proposal."""
    data = dataset()
    row, = [r for r in data.rows if r['task_id'] == case['id'] and r['status'] == 'verified'
            and data.semantic[r['slot_id']] == 'rejected']
    sid = row['slot_id']
    last = data.responses[sid]['repair'][-1]
    change, = last['parsed_response']['replacements']
    review = data.reviews[sid, last['attempt']]
    path, name = case['target']
    sources = dict(case['sources'])
    if ((path, name) != (change['path'], change['qualified_name']) or not last['patch_applied']
            or not review['is_last_attempt'] or review['status'] != 'rejected'):
        raise ValueError('Historical proposal mismatch')
    sources[path] = replace_function(sources[path], name, change['content'])
    if sha(sources[path]) != review['after_source_sha256']:
        raise ValueError('Historical rejected patch cannot be reconstructed')
    return sources


def _inputs(task, version):
    case, validation = task['case'], task['validation']
    if version == 'rejected':
        sources = rejected_source(case)
    else:
        sources = validation['reference_sources'] if version == 'reference' else case['sources']
    tests = {**case['original_tests'], EXTRA: validation['holdout_tests'][EXTRA]}
    return sources, tests, case['support']


def run_controls(directory, tasks, *, versions=('reference', 'mutant'), workers=4):
    directory.mkdir(parents=True, exist_ok=False)

    def check(pair):
        name, version = pair
        sources, tests, support = _inputs(tasks[name], version)
        repo = Repository(name, 'p08d4-' + version, tuple(sources), tuple(tests))
        with tempfile.TemporaryDirectory(prefix='d4-control-') as folder:
            root = Path(folder).resolve()
            write_files(root, sources)
            write_files(root, tests)
            _write_support(root, support)
            result = run_tests(root, repo, image_id=IMAGE, artifact_root=directory / name / version,
                               support_files=tuple(support), test_targets=(EXTRA,))
        run = result.run
        print(name, version, run.passed, run.failed, run.errors, run.skipped, flush=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(check, ((n, v) for n in tasks for v in versions)))
    return validate_controls(directory, tasks, versions=versions)


def validate_controls(directory, tasks, *, versions=('reference', 'mutant')):
    """Re-read the executed inventory and JUnit, never trust a cached green flag."""
    controls = {}
    for name, task in tasks.items():
        controls[name] = {}
        for version in versions:
            records = list((directory / name / version).glob('*/run.json'))
            if len(records) != 1:
                raise ValueError(f'{name}: missing or ambiguous {version} control')
            record, = records
            data = json.loads(record.read_bytes())
            manifest = json.loads(record.with_name('manifest.json').read_bytes())
            files = sorted([p, sha(v)] for group in _inputs(task, version) for p, v in group.items())
            if (manifest['files'] != files or manifest['project_id'] != name
                    or manifest['image_id'] != IMAGE or not manifest['cleanup_ok']
                    or data['snapshot_digest'] != context_digest((), (), files)
                    or '--network=none' not in manifest['command']
                    or manifest['command'][-1] != json.dumps([EXTRA]) or data['run_id'] != record.parent.name):
                raise ValueError(f'{name}: control inputs changed')
            xml = record.with_name('junit.xml').read_bytes()
            run = classify_result(data['run_id'], data['snapshot_digest'], data['exit_code'], xml,
                                  image_id=IMAGE, manifest=files, test_targets=(EXTRA,))
            if (any(data[k] != getattr(run, k) for k in ('passed', 'failed', 'skipped', 'errors'))
                    or not (run.successful if version in ('reference', 'repaired') else run.repairable_assertion)):
                raise ValueError(f'{name}: {version} control failed')
            controls[name][version] = dict(run_id=run.run_id, snapshot=run.snapshot_digest,
                                           passed=run.passed, failed=run.failed, skipped=run.skipped,
                                           junit_sha256=sha(xml))
    return controls
