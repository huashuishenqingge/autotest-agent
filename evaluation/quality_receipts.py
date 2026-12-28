"""Portable checks on the V2 reference, mutant and fresh replay summaries."""
import re

from agents.repairer import context_digest
from evaluation.quality import file_nodes, fingerprint, observations, references, sha
from experiments.runtime_v2 import IMAGE

SCHEMA = 'p08d5-observations-v1'
COUNTS = ('passed', 'failed', 'errors', 'skipped')
FIELDS = ('run_id', 'snapshot_digest', 'exit_code', 'cleanup_ok', 'junit_sha256', 'log_sha256') + COUNTS
INTERRUPTIONS = {124, 125, 126, 127, 137}
PASSES = ('B', 'C')


def interrupted(run):
    if run['exit_code'] not in INTERRUPTIONS:
        return False
    if any(run[k] for k in COUNTS):
        raise ValueError('Inconsistent interruption')
    return True


def frozen_evaluator(data):
    path = 'validation/p08b-v2-evaluation.json'
    receipt = data._read('evidence/p08b-v2-freeze.json')
    digest, = (f['sha256'] for f in receipt['files'] if f['path'] == path)
    return data._read(path, digest)['tasks']


def input_revision(data, suite, evaluator):
    """Validate both snapshots from frozen file inventories, without upstream checkouts."""
    name = suite.row['task_id']
    inventory = data.tasks[name]['inventory']
    mutant = tuple(evaluator[name]['mutant_source_hashes'].items())
    original = tuple(inventory['sources'].items())
    fixed = tuple(inventory['tests'].items()) + tuple(inventory['support'].items())
    tests = tuple((f['path'], f['sha256']) for f in suite.files)
    if (any(sha(f['content']) != f['sha256'] or f['slot_id'] != suite.row['slot_id'] for f in suite.files)
            or evaluator[name]['reference_source_hashes'] != dict(original)
            or evaluator[name]['defect_type'] != suite.row['defect_type']):
        raise ValueError('Unrelated test file or task')
    for run, source in ((suite.original, original), (suite.mutant, mutant)):
        if run and context_digest((), (), source + fixed + tests) != run['snapshot_digest']:
            raise ValueError('Incorrect archived snapshot')
    return 'experiment-sha256:' + context_digest((), (), mutant + fixed)


def check_result(run, nodes, suite, archive=None):
    """Check node attribution and distinguish no observations from a successful empty suite."""
    digest = (archive or suite.original)['snapshot_digest']
    if (run['snapshot_digest'] != digest or not re.fullmatch('[a-f0-9]{32}', run['run_id'])
            or any(not re.fullmatch('[a-f0-9]{64}', run[f]) for f in
                   ('manifest_sha256', 'junit_sha256', 'log_sha256'))
            or run['cleanup_ok'] is not True or type(run['unapproved_skips']) is not bool
            or fingerprint(nodes) != run['generated_sha256']
            or any(type(run[k]) is not int or run[k] < 0 for k in (*COUNTS, 'exit_code'))):
        raise ValueError('Invalid run identity or counters')
    if archive and (any(run[k] != archive[k] for k in FIELDS)
                    or run['manifest_sha256'] != archive['actual_manifest_sha256']):
        raise ValueError('Archived execution mismatch')
    if (nodes != sorted(nodes) or len({(c, n) for c, n, _ in nodes}) != len(nodes)
            or sum(len(file_nodes(nodes, f['path'])) for f in suite.files) != len(nodes)
            or any(not n or not re.fullmatch(r'pass|skipped|error|assertion|exception:[a-zA-Z_][\w.]{0,95}', k)
                   for c, n, k in nodes)):
        raise ValueError('Invalid or duplicate generated node')
    kinds = {k for _, _, k in nodes if k == 'assertion' or k.startswith('exception:')}
    if (set(run['examples']) != kinds or
            any([c, n, k] not in nodes or not isinstance(text, str) or len(text) > 180
                for k, (c, n, text) in run['examples'].items())):
        raise ValueError('Unbound failure example')
    counts = observations(nodes)
    code = run['exit_code']
    kind = run['current_kind']
    if (counts['pass'] > run['passed'] or counts['error'] > run['errors']
            or counts['skipped'] > run['skipped'] or counts['assertion'] + counts['exception'] > run['failed']
            or (run['unapproved_skips'] and not run['skipped'])):
        raise ValueError('Inconsistent JUnit totals')
    if interrupted(run):
        if nodes or kind != ('timeout' if code == 124 else 'environment'):
            raise ValueError('Interrupted run cannot have usable results')
    elif code == 0:
        if kind or run['failed'] or run['errors'] or not run['passed'] or run['unapproved_skips']:
            raise ValueError('Invalid pass')
    elif code == 1 and run['failed'] and not run['errors']:
        if kind not in ('test_assertion', 'environment'):
            raise ValueError('Missing failure category')
        if counts['assertion'] + counts['exception'] == run['failed']:
            expected = 'environment' if counts['exception'] or run['unapproved_skips'] else 'test_assertion'
            if kind != expected:
                raise ValueError('Assertion or exception classification mismatch')
    elif kind not in ('test_collection', 'environment', 'invalid_output'):
        raise ValueError('Inconsistent incomplete run')


def identity(suite, data):
    row = suite.row
    return {'slot_id': row['slot_id'], 'round': suite.number, 'task_id': row['task_id'],
            'project_id': row['project_id'], 'revision': data.projects[row['project_id']]['commit'],
            'group': row['group'], 'repeat': row['repeat'], 'files': [f['sha256'] for f in suite.files]}


def isolated_archive(data, suite):
    if suite.row['repair'] is None or suite.number != len(suite.row['generation_rounds']):
        return None
    rid, = (v['run_id'] for v in suite.row['execution_refs'] if v['label'] == 'generated-only')
    return data.runs[rid]


def check_isolated(data, suite, entry):
    """A positive attributed to a generated test must also survive isolated collection."""
    archive = isolated_archive(data, suite)
    run = entry.get('generated_only')
    if not archive:
        if run is not None:
            raise ValueError('Isolated alert assigned to an unrelated round')
        return None
    full = entry['mutant']
    if (not run or not full or run['run_id'] != archive['run_id']
            or run['snapshot_digest'] != full['snapshot_digest']
            or run['generated_sha256'] != full['generated_sha256']):
        raise ValueError('Alert differs when running generated tests alone')
    return archive


def check_population(data, evidence):
    suites = list(references(data))
    sets, outcomes = evidence['sets'], evidence['outcomes']
    if (evidence['schema'] != SCHEMA or evidence['image_id'] != IMAGE
            or set(sets) != {s.key for s in suites} or len(sets) != 228):
        raise ValueError('Incorrect reference population')
    evaluator = frozen_evaluator(data)
    used, runs = set(), set()
    for s in suites:
        entry = sets[s.key]
        input_revision(data, s, evaluator)
        if (entry['identity'] != identity(s, data) or len(entry['reference']) != 3
                or (entry['mutant'] is None) != (s.mutant is None)):
            raise ValueError('Mismatched suite ' + s.key)
        roles = list(zip(entry['reference'], [s.original, None, None]))
        missing = {p for p, r in zip(PASSES, entry['reference'][1:]) if interrupted(r)}
        if set(entry.get('diagnostics', {})) != missing:
            raise ValueError('Unexpected or omitted diagnostic run')
        roles.extend((entry['diagnostics'][p], None) for p in missing)
        if s.mutant:
            roles.append((entry['mutant'], s.mutant))
        isolated = check_isolated(data, s, entry)
        if isolated:
            roles.append((entry['generated_only'], isolated))
        for r, archive in roles:
            rid = r['run_id']
            key = r['generated_sha256']
            if (rid in runs or (not archive and rid in data.runs) or key not in outcomes):
                raise ValueError('Reused execution or missing outcome')
            check_result(r, outcomes[key], s, archive)
            runs.add(rid)
            used.add(key)
    if used != set(outcomes):
        raise ValueError('Unreferenced generated outcomes')
