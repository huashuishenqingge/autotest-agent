"""Portable consistency check for the directed sample. No Docker, credentials or private logs."""
from collections import Counter
from functools import lru_cache
import json

from agents.repairer import context_digest
from experiments.recheck import EXTRA, IDS, historical_rows, sha
from repair.fixtures import PROJECT_ROOT
from web.experiments import dataset

EVIDENCE = PROJECT_ROOT / 'evidence/p08d4-recheck.json'


def classify_stop(status, stages):
    if status == 'invalid_test_oracle':
        kind = stages['reference-1']['kind']
        return {'environment': 'reference_unavailable', 'timeout': 'reference_unavailable',
                'test_collection': 'reference_collection', 'test_assertion': 'reference_assertion'}.get(
                    kind, 'reference_other')
    if status == 'repair_patch_execution_failed' and stages['visible_run']['exit_code'] == 125:
        return 'visible_unavailable'
    return status


def proposal_digest(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')))


def history():
    data = dataset()
    result = {}
    for name, rows in historical_rows().items():
        generation = Counter()
        for row in rows:
            if row['status'] != 'generation_failed':
                continue
            final = row['generation_rounds'][-1]
            response = data.responses[row['slot_id']]['generation'][-1]['parsed_response']
            if (final['transport_metadata'] or {}).get('network_error_type') == 'TimeoutError':
                cause = 'timeout'
            elif response is None:
                cause = 'no_parsed_response'
            elif not {'task_id', 'base_revision', 'files', 'rationale'}.issubset(response):
                cause = 'missing_fields'
            elif any(f['path'] in row['generation_rounds'][0]['generated_paths'] for f in response['files']):
                cause = 'reused_test_path'
            else:
                raise ValueError('Unreviewed historical generation failure')
            generation[cause] += 1
        result[name] = {
            'slots': [row['slot_id'] for row in rows],
            'outcomes': dict(Counter('semantic_rejection' if data.semantic[row['slot_id']] == 'rejected'
                                     and row['status'] == 'verified' else row['status'] for row in rows)),
            'generation': dict(generation),
        }
    return result


@lru_cache(maxsize=1)
def _subjects():
    data = dataset()
    freeze = json.loads((PROJECT_ROOT / 'evidence/p08b-v2-freeze.json').read_bytes())
    identity = 'validation/p08b-v2-evaluation.json'
    raw = (PROJECT_ROOT / identity).read_bytes().replace(b'\r\n', b'\n')
    if {r['path']: r['sha256'] for r in freeze['files']}[identity] != sha(raw):
        raise ValueError('Original evaluator receipt changed')
    private = json.loads(raw)['tasks']
    return {key: (data.tasks[key], private[key]) for key in IDS}


def subject(name):
    task, private = _subjects()[name]
    extra = (PROJECT_ROOT / 'validation/p08d4' / (name + '.py')).read_text(encoding='utf-8')
    if private['reference_source_hashes'] != task['inventory']['sources']:
        raise ValueError('Inconsistent source inventory')
    return dict(name=name, project=task['project_id'], target=task['target'], category=private['defect_type'],
                reference=task['inventory']['sources'], mutant=private['mutant_source_hashes'],
                tests=task['inventory']['tests'], support=task['inventory']['support'],
                holdout={p: f['sha256'] for p, f in private['holdout_tests'].items()}, extra=sha(extra))


def snapshot(case, version, *, generated=None, extra=False, holdout=False, patch=None):
    sources = dict(case[version])
    if patch:
        sources[case['target']['path']] = patch
    groups = [sources, case['tests'], case['support'], generated or {}]
    if extra:
        groups.append({EXTRA: case['extra']})
    if holdout:
        groups.append(case['holdout'])
    return context_digest((), (), [(p, digest) for group in groups for p, digest in group.items()])


def check_pair(first, repeat):
    keys = ('snapshot_digest', 'passed', 'failed', 'errors', 'skipped', 'exit_code', 'kind', 'targets_sha256')
    if first['run_id'] == repeat['run_id'] or any(first[k] != repeat[k] for k in keys):
        raise ValueError('Offline replay differs from the original stage')


def check_verified(case, entry):
    stages = entry['stages']
    generation, repair = entry['generation'], entry['repair']
    baseline = snapshot(case, 'mutant')
    tests = {f['path']: sha(f['content']) for f in generation['files']}
    if (not tests or not all(p.startswith('tests/generated/') for p in tests)
            or len(tests) != len(generation['files'])
            or generation['base_revision'] != 'experiment-sha256:' + baseline
            or repair['task_id'] != generation['task_id'] or repair['base_revision'] != generation['base_revision']
            or repair['based_on_run_id'] != stages['repair_reproduction']['run_id']):
        raise ValueError('Inconsistent generation or repair identity')
    change, = repair['replacements']
    if any(change[k] != case['target'][k] for k in ('path', 'qualified_name')):
        raise ValueError('Wrong repaired target')
    patch = entry['patch']['source_sha256']
    if entry['patch']['same_bytes'] != (patch == case['reference'][change['path']]):
        raise ValueError('Reference comparison mismatch')
    full = snapshot(case, 'mutant', generated=tests)
    failures = {'round-1', 'generated-only', 'repair_initial_failure', 'repair_reproduction'}
    expected = {'baseline': baseline, 'reference-baseline': snapshot(case, 'reference'),
                'reference-1': snapshot(case, 'reference', generated=tests),
                'repair_baseline': baseline, **{k: full for k in failures},
                'visible_run': snapshot(case, 'mutant', generated=tests, patch=patch),
                'repair_independent_validation': snapshot(case, 'mutant', generated=tests,
                                                          patch=patch, extra=True, holdout=True)}
    if set(expected) != set(stages):
        raise ValueError('Incomplete execution history')
    baseline_targets = [path for path in case['tests'] if
                        path.rsplit('/', 1)[-1].startswith('test_') or path.endswith('_test.py')]
    for stage, digest in expected.items():
        run = stages[stage]
        targets = {'baseline': baseline_targets, 'generated-only': tests}.get(stage, ())
        if (run['snapshot_digest'] != digest or run['targets_sha256'] != sha(json.dumps(sorted(targets)))
                or run['errors']
                or (stage in failures and not (run['kind'] == 'test_assertion' and run['failed'] > 0
                                              and run['exit_code'] == 1))
                or (stage not in failures and (run['kind'] or run['failed'] or run['exit_code']
                                               or not run['passed']))):
            raise ValueError('Broken evidence for ' + stage)
    if len(entry['comparisons']) != 2:
        raise ValueError('Missing comparison')
    pairs = (('round-1', 'repair_initial_failure'), ('repair_initial_failure', 'repair_reproduction'))
    for (a, b), check in zip(pairs, entry['comparisons']):
        if not check['matched'] or check['reason'] not in ('exact', 'dynamic_values_only'):
            raise ValueError('Unreproduced failure')
        for label, side in ((a, 'first'), (b, 'second')):
            for key in ('run_id', 'junit_sha256'):
                if check[side + '_' + key] != stages[label][key]:
                    raise ValueError('Comparison not bound to JUnit history')
    if stages['repair_independent_validation']['passed'] <= stages['visible_run']['passed']:
        raise ValueError('No extra evaluation tests executed')


def check_replay(case, live, replay):
    if replay['status'] != 'verified' or replay['calls'] or live['patch'] != replay['patch']:
        raise ValueError('Replay must be offline and verify the same patch')
    check_verified(case, replay)
    for name, original in live['stages'].items():
        check_pair(original, replay['stages'][name])
    for key in ('generation', 'repair'):
        def contents(data):
            return {k: v for k, v in data[key].items() if k not in ('task_id', 'based_on_run_id')}
        if contents(live) != contents(replay) or live[key]['task_id'] == replay[key]['task_id']:
            raise ValueError('Replay rewrote a proposal or reused a task')


def audit(data):
    """Recompute denominators and bindings. Local XML reclassification is in collect_p08d4."""
    from experiments.runtime_v2 import IMAGE
    from experiments.recheck_prompts import SCOPE
    from scripts.recheck_p08d4 import MODEL

    original = history()
    if (data['schema'] != 'p08d4-recheck-v1' or data['scope'] != SCOPE or data['image'] != IMAGE
            or data['model'] != MODEL or set(data['cases']) != set(IDS)):
        raise ValueError('Wrong sample or runtime')
    counts = Counter()
    run_ids = set()
    def record(uid):
        if not uid or uid in run_ids:
            raise ValueError('Missing or reused execution identity')
        run_ids.add(uid)
    for name, row in data['cases'].items():
        case = subject(name)
        if (row['history'] != original[name] or row['project'] != case['project']
                or row['category'] != case['category'] or row['target'] != case['target']
                or row['extra_sha256'] != case['extra']):
            raise ValueError('Changed historic slot, target or evaluator')
        for ver in ('reference', 'mutant'):
            check = row['controls'][ver]
            record(check['run_id'])
            if (check['snapshot'] != snapshot(case, ver, extra=True) or
                    (ver == 'reference' and (check['failed'] or not check['passed'])) or
                    (ver == 'mutant' and not check['failed'])):
                raise ValueError('Control does not distinguish the defect')
            counts[ver + '_passed'] += check['passed']
            counts[ver + '_failed'] += check['failed']
        attempts = row['attempts']
        if (not 1 <= len(attempts) <= 3 or any(a['status'] == 'verified' for a in attempts[:-1])
                or attempts[-1]['status'] != 'verified'):
            raise ValueError('Missing, excessive or out-of-order attempt')
        for i, attempt in enumerate(attempts, start=1):
            if (attempt['number'] != i or len(attempt['calls']) > 2
                    or attempt['reason'] != classify_stop(attempt['status'], attempt['stages'])):
                raise ValueError('Invalid B1 budget')
            counts['attempts'] += 1
            label = 'primary' if i == 1 else 'supplement'
            counts[label + '_attempts'] += 1
            counts[label + '_verified'] += int(attempt['status'] == 'verified')
            for stage in attempt['stages'].values():
                record(stage['run_id'])
                counts['live_stages'] += 1
            for j, call in enumerate(attempt['calls']):
                proposal = attempt.get('repair' if j else 'generation')
                if (call['model'] != MODEL or not 0 < call['characters'] <= 16000
                        or call['parsed_sha256'] != proposal_digest(proposal)
                        or {f['kind'] for f in call['project_files']} != {'readme', 'config'}):
                    raise ValueError('Wrong model or context')
                counts['requests'] += 1
                counts[label + '_requests'] += 1
                counts['repair_calls' if j else 'generation_calls'] += 1
                usage = (call['transport'] or {}).get('usage')
                if not usage:
                    counts['unknown_usage'] += 1
                    continue
                if (usage['prompt_tokens'] + usage['completion_tokens'] != usage['total_tokens']
                        or not 0 < usage['completion_tokens'] <= 2048):
                    raise ValueError('Inconsistent reported usage')
                counts.update(usage)
                counts[label + '_tokens'] += usage['total_tokens']
        live, replay = attempts[-1], row['replay']
        if len(live['calls']) != 2 or live['number'] != replay['number']:
            raise ValueError('Incomplete generation or repair receipts')
        check_verified(case, live)
        check_replay(case, live, replay)
        for prior in row['interrupted_replays']:
            if prior['calls'] or prior['number'] != live['number'] or prior['status'] == 'verified':
                raise ValueError('Invalid interrupted replay')
            missing = 0
            for label, run in prior['stages'].items():
                record(run['run_id'])
                expected = live['stages'][label]
                counts['interrupted_offline_stages'] += 1
                if run['exit_code'] in (124, 125):
                    if (expected['snapshot_digest'] != run['snapshot_digest']
                            or expected['targets_sha256'] != run['targets_sha256']):
                        raise ValueError('Interrupted replay inputs changed')
                    missing += 1
                else:
                    check_pair(expected, run)
            if not missing:
                raise ValueError('Not an interrupted replay')
            counts['interrupted_replays'] += 1
        basis = {IDS[0]: 'weekday_order', IDS[7]: 'exception_order'}.get(name, 'reference_bytes')
        if (live['patch']['reviewer_basis'] != basis
                or (basis == 'reference_bytes') != live['patch']['same_bytes']):
            raise ValueError('Unreviewed source difference')
        counts['reviewed'] += 1
        for run in replay['stages'].values():
            record(run['run_id'])
            counts['offline_stages'] += 1
        counts['replayed'] += 1
        counts['reference_bytes'] += int(live['patch']['same_bytes'])
        counts['reference_ast'] += int(live['patch']['same_ast'])
        counts['verified'] += 1
        for stage, stat in (('generated-only', 'failed'), ('repair_independent_validation', 'passed'),
                            ('repair_independent_validation', 'skipped')):
            counts[stage + '_' + stat] += live['stages'][stage][stat]

    old = data['rejected_control']
    record(old['run_id'])
    rejected = next(r for r in historical_rows()[IDS[0]] if r['status'] == 'verified')
    patch = dataset().patches[rejected['slot_id']][-1]['review']['after_source_sha256']
    if (old['snapshot'] != snapshot(subject(IDS[0]), 'mutant', extra=True, patch=patch)
            or (old['passed'], old['failed']) != (7, 2)):
        raise ValueError('Old rejected change not distinguished')
    for stage in data['diagnostics']:
        record(stage['run_id'])
        lost = data['cases'][stage['case']]['attempts'][stage['attempt']-1]['stages'][stage['stage']]
        if (lost['exit_code'] != 125 or stage['snapshot_digest'] != lost['snapshot_digest']
                or stage['targets_sha256'] != lost['targets_sha256'] or not stage['passed']
                or stage['exit_code'] or stage['errors'] or stage['failed']):
            raise ValueError('Lost execution diagnostic mismatch')
    matrix = data['weekday_matrix']
    base = subject(IDS[0])
    base['extra'] = sha((PROJECT_ROOT / 'validation/p08d4/auxiliary/ordinal_matrix.py').read_text(encoding='utf-8'))
    final = data['cases'][IDS[0]]['attempts'][-1]['patch']['source_sha256']
    for ver, digest in (('reference', snapshot(base, 'reference', extra=True)),
                        ('repaired', snapshot(base, 'mutant', extra=True, patch=final))):
        run = matrix[ver]
        record(run['run_id'])
        if run['snapshot'] != digest or (run['passed'], run['failed'], run['skipped']) != (1, 0, 0):
            raise ValueError('Weekday comparison failed')
    counts['total_executions'] = len(run_ids)
    return dict(counts)


def load_receipt():
    data = json.loads(EVIDENCE.read_bytes())
    summary = audit(data)
    if summary != data['summary']:
        raise ValueError('Portable summary differs from recomputed results')
    return data


if __name__ == '__main__':
    print(json.dumps(load_receipt()['summary'], indent=2, sort_keys=True))
