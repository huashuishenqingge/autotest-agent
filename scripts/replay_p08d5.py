"""Two fresh reference runs for each archived V2 suite. No source changes or model access."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import json
from pathlib import Path
import re
import subprocess
import tempfile

from agents.repairer import context_digest
from evaluation.quality import references, sha
from evaluation.quality_receipts import PASSES, interrupted
from execution.docker_runner import docker_command, run_tests
from experiments.formal_tasks_v2 import load_formal_tasks
from experiments.runner import _write_support
from experiments.runtime_v2 import IMAGE, expected_runtime, validate_runtime
from repair.fixtures import PROJECT_ROOT, write_files
from scripts.audit_p08c1_history import checked
from web.experiments import dataset
from workflow.state import Repository

ARTIFACTS = PROJECT_ROOT / 'artifacts/p08d5'


def prepared(suite, task):
    """Recompute the original revision and bind *all* bytes before staging any files."""
    case = task['case']
    sources = task['validation']['reference_sources']
    tests = dict(case['original_tests'])
    support = case['support']
    support_hashes = tuple((p, sha(b)) for p, b in support.items())
    revision = 'experiment-sha256:' + context_digest(tuple(case['sources'].items()),
                                                      tuple(tests.items()), support_hashes)
    for f in suite.files:
        p = f['path']
        if (f['slot_id'] != suite.row['slot_id'] or not p.startswith('tests/generated/')
                or not p.endswith('.py') or p in tests or sha(f['content']) != f['sha256']):
            raise ValueError('Invalid generated file')
        tests[p] = f['content']
    digest = context_digest(tuple(sources.items()), tuple(tests.items()), support_hashes)
    if digest != suite.original['snapshot_digest'] or case['id'] != suite.row['task_id']:
        raise ValueError('Unmatched reference snapshot')
    repo = Repository(case['id'], revision, tuple(sources), tuple(tests), (case['target'][1],))
    return repo, sources, tests, support


def check_manifest(manifest, suite, rid, revision, digest, *, test_targets=()):
    cmd = manifest['command']
    template = docker_command(Path('snapshot'), 'autotest-' + rid, IMAGE, suite.policy,
                              test_targets=test_targets)
    mount = template.index('--mount') + 1
    if (len(cmd) != len(template) or not cmd[mount].startswith('type=bind,src=')
            or not cmd[mount].endswith(',dst=/workspace,readonly') or cmd[mount].count(',') != 3):
        raise ValueError('Unexpected workspace or test selection')
    template[mount] = cmd[mount]  # Temporary paths differ on every execution.
    if (cmd != template or manifest['image_id'] != IMAGE or manifest['policy'] != asdict(suite.policy)
            or manifest['project_id'] != suite.row['task_id'] or manifest['base_revision'] != revision
            or context_digest((), (), manifest['files']) != digest):
        raise ValueError('Changed execution manifest')


def archived(manifest_run):
    folder = (PROJECT_ROOT / manifest_run['artifact_directory']).resolve(strict=True)
    if (not folder.is_relative_to(PROJECT_ROOT / 'artifacts/p08b-v2-campaign')
            or folder.name != manifest_run['run_id']):
        raise ValueError('Unexpected archive location')
    return folder, json.loads(checked(folder / 'manifest.json', manifest_run['actual_manifest_sha256']))


def saved(directory):
    folders = list(directory.iterdir())
    if (len(folders) != 1 or not re.fullmatch('[a-f0-9]{32}', folders[0].name)
            or folders[0].resolve().parent != directory.resolve()
            or not all((folders[0] / p).is_file() for p in ('run.json', 'manifest.json', 'junit.xml', 'log.txt'))):
        raise ValueError('Missing or incomplete replay ' + directory.name)
    folder, = folders
    run = json.loads((folder / 'run.json').read_bytes())
    if run['run_id'] != folder.name:
        raise ValueError('Unmatched replay ID')
    return folder, run, json.loads((folder / 'manifest.json').read_bytes())


def execute(suite, inputs, parent):
    directory = parent / suite.key
    if not directory.exists():
        repo, sources, tests, support = inputs
        directory.mkdir(exist_ok=False)
        with tempfile.TemporaryDirectory(prefix='d5-ref-') as tmp:
            root = Path(tmp).resolve()
            write_files(root, sources)
            write_files(root, tests)
            _write_support(root, support)
            run_tests(root, repo, image_id=IMAGE, policy=suite.policy, artifact_root=directory,
                      support_files=tuple(support))
    _, run, manifest = saved(directory)
    digest = suite.original['snapshot_digest']
    check_manifest(manifest, suite, run['run_id'], inputs[0].revision, digest)
    if run['snapshot_digest'] != digest or not manifest['cleanup_ok']:
        raise ValueError('Replay input changed or cleanup incomplete')
    return run['exit_code']


def preflight():
    validate_runtime(expected_runtime())
    tasks = load_formal_tasks(PROJECT_ROOT / 'experiments/p08b-v2-tasks.json',
                              PROJECT_ROOT / 'validation/p08b-v2-evaluation.json',
                              catalog_path=PROJECT_ROOT / 'experiments/projects.json',
                              reference_root=PROJECT_ROOT / 'reference/p08',
                              resource_root=PROJECT_ROOT / 'artifacts/p08a/image/wheels')
    by_id = {t['case']['id']: t for t in tasks}
    jobs = []
    for suite in references(dataset()):
        inputs = prepared(suite, by_id[suite.row['task_id']])
        _, manifest = archived(suite.original)
        check_manifest(manifest, suite, suite.original['run_id'], inputs[0].revision,
                       suite.original['snapshot_digest'])
        jobs.append((suite, inputs))
    if len(jobs) != 228 or len({s.original['run_id'] for s, _ in jobs}) != len(jobs):
        raise ValueError('Incomplete V2 reference population')
    return jobs


def diagnose(jobs):
    """One separate single-worker observation per lost receipt. Never replace a primary run."""
    pending = []
    for name in PASSES:
        for s, inputs in jobs:
            folder, run, manifest = saved(ARTIFACTS / name / s.key)
            if interrupted(run):
                check_manifest(manifest, s, run['run_id'], inputs[0].revision, s.original['snapshot_digest'])
                if ((folder / 'junit.xml').read_bytes() or not manifest['cleanup_ok']
                        or run['snapshot_digest'] != s.original['snapshot_digest']):
                    raise ValueError('Cannot diagnose a completed or mismatched observation')
                pending.append((name, s, inputs))
    for name, s, inputs in pending:
        parent = ARTIFACTS / 'diagnostics' / name
        parent.mkdir(parents=True, exist_ok=True)
        print(name, s.key, 'diagnostic exit', execute(s, inputs, parent), flush=True)
    print('Interrupted runs retained:', len(pending))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--run', action='store_true', help='Explicitly start or resume both passes')
    mode.add_argument('--diagnose', action='store_true', help='Separate check of interrupted replays only')
    parser.add_argument('--workers', type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    jobs = preflight()
    print('Prepared', len(jobs), 'matching reference snapshots', flush=True)
    if not (args.run or args.diagnose):
        return
    subprocess.run(['docker', 'image', 'inspect', IMAGE], stdout=subprocess.DEVNULL,
                   check=True, timeout=30)
    if args.diagnose:
        return diagnose(jobs)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for name in PASSES:
            parent = ARTIFACTS / name
            parent.mkdir(parents=True, exist_ok=True)
            counts = Counter()
            # Reserve only the next block so a host problem cannot consume the whole sample.
            for i in range(0, len(jobs), 10):
                batch = [pool.submit(execute, s, inputs, parent) for s, inputs in jobs[i:i+10]]
                try:
                    codes = [f.result() for f in as_completed(batch)]
                except BaseException:
                    for future in batch:
                        future.cancel()
                    raise
                counts.update(codes)
                print(name, sum(counts.values()), 'exit codes', dict(counts), flush=True)
                if not any(code in (0, 1) for code in codes):
                    raise RuntimeError('No complete executions in block, check Docker')


if __name__ == '__main__':
    main()
