"""Shared checks for the portable project results used by the website and CLI."""
from collections import Counter
import hashlib
import json
import re

from agents.repairer import context_digest
from execution.proposals import checked_path
from experiments.runtime_v2 import IMAGE
from models.adapter import strict_json
from repair.fixtures import PROJECT_ROOT
from web.projects import catalog, interrupted, VERSION, WEB_SCOPE
from workflow.state import relative_path

RECEIPT = PROJECT_ROOT / 'evidence/p08d6-web-runs.json'
SCHEMA = 'p08d6-acceptance-v1'
MODEL = 'deepseek-flash'
OBSERVATION_SHA = '05633651c14669c07f4257acffc8c1158085e39ca785b926d881277258133ff0'
STAGES = ('baseline', 'reference-baseline', 'reference-1', 'round-1', 'generated-only',
          'repair-baseline', 'initial', 'reproduction', 'visible', 'independent')
FAILURES = {'round-1', 'generated-only', 'initial', 'reproduction'}


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def canonical_digest(data):
    return sha(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':')))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def subjects():
    # catalog() checks every source document against the immutable V2 freeze.
    projects = catalog()
    public = json.loads((PROJECT_ROOT/'experiments/p08b-v2-tasks.json').read_bytes())['tasks']
    private = json.loads((PROJECT_ROOT/'validation/p08b-v2-evaluation.json').read_bytes())['tasks']
    inputs = {t['id']: t['inventory'] for t in public}
    cases = {}
    for project in projects:
        for task in project['tasks']:
            name = task['id']
            inv, oracle = inputs[name], private[name]
            cases[name] = dict(project={k: project[k] for k in ('id', 'url', 'tag', 'commit')}, task=task,
                               reference=inv['sources'], tests=inv['tests'], support=inv['support'],
                               mutant=oracle['mutant_source_hashes'],
                               holdout={p: f['sha256'] for p, f in oracle['holdout_tests'].items()})
    return cases


def snapshot(case, stage, generated, source_after):
    require(stage in (*STAGES, 'regression', 'after-rollback'), 'Unknown execution stage')
    sources = dict(case['reference' if stage.startswith('reference-') else 'mutant'])
    if stage in ('visible', 'regression', 'independent'):
        require(source_after, 'Missing proposed source digest')
        sources[case['task']['path']] = source_after
    files = [sources, case['tests'], case['support']]
    if stage not in ('baseline', 'repair-baseline', 'reference-baseline', 'regression'):
        files.append(generated)
    if stage == 'independent':
        files.append(case['holdout'])
    return context_digest((), (), [(p, value) for group in files for p, value in group.items()])


def _verify_success(result, proof, rows):
    require(tuple(rows) == STAGES, 'Incomplete verified sequence')
    for label, (run, item) in rows.items():
        require(run['cleanup_ok'] and not run['errors'], 'Execution or cleanup error')
        if label in FAILURES:
            require(run['failed'] and run['exit_code'] == 1 and run['failure_kind'] == 'test_assertion',
                    'No reproducible assertion')
        else:
            require(run['passed'] > 0 and not run['failed'] and not run['exit_code'] and not run['failure_kind'],
                    'Missing successful run')
    require(rows['independent'][0]['passed'] > rows['visible'][0]['passed'], 'No independent tests executed')
    pairs = [('round-1', 'initial'), ('initial', 'reproduction')]
    require(len(proof['comparisons']) == 2, 'Missing reproduction receipt')
    for (a, b), check in zip(pairs, proof['comparisons']):
        require(check['matched'] and check['reason'] in ('exact', 'dynamic_values_only'), 'Reproduction failed')
        for side, key in (('first', a), ('second', b)):
            run, item = rows[key]
            require(check[side+'_run_id'] == run['run_id'] and check[side+'_junit_sha256'] == item['junit_sha256'],
                    'Unbound reproduction receipt')
    require(result['tests'] and result['patch_diff'] and [c['role'] for c in result['calls']] == ['generate', 'repair'],
            'Verified result lacks model replies, tests or patch')


def _check_row(job, proof, case, executions):
    name, result = job['case_id'], job['result']
    require(set(job) == set('id case_id mode status cancel created updated result'.split())
            and re.fullmatch('[0-9a-f]{32}', job['id']) and job['mode'] == 'project' and not job['cancel']
            and job['updated'] >= job['created'] and canonical_digest(job) == proof['download_sha256'],
            'Unrecognized or modified job')
    fields = ('schema evidence origin scope project task run_id input_revision image_id status semantic '
              'elapsed_seconds stages coverage calls tests rationale patch_diff diagnosis')
    require(set(result) == set(fields.split()) and result['evidence'] == 'real-project'
            and result['schema'] == VERSION and result['scope'] == WEB_SCOPE and result['image_id'] == IMAGE
            and result['origin'] == 'injected' and result['project'] == case['project'] and result['task'] == case['task']
            and result['run_id'] == job['id'], 'Unexpected task identity or output fields')
    require(result['input_revision'] == 'experiment-sha256:' + snapshot(case, 'baseline', {}, None),
            'Wrong reviewed task revision')
    ok = result['status'] == 'verified'
    require(job['status'] == ('succeeded' if ok else 'failed') and
            result['semantic'] == ('pending' if ok else 'not_verified'), 'Incorrect web or semantic result')
    require(re.fullmatch('[0-9a-f]{64}', proof['experiment_sha256']), 'Bad experiment digest')
    require(len(result['calls']) <= 2 and all(
        set(c) == {'model', 'role', 'usage'} and c['model'] == MODEL and c['role'] in ('generate', 'repair')
        and set(c['usage']) <= {'prompt_tokens', 'completion_tokens', 'total_tokens'}
        and all(type(v) is int and v >= 0 for v in c['usage'].values()) for c in result['calls']),
        'Unexpected model or usage')
    require(set(result['coverage']) <= {'baseline', 'round-1', 'repaired-visible'}
            and all(set(v) == {'lines', 'branches'} and all(
                set(count) == {'covered', 'total'} and type(count['covered']) is int
                and type(count['total']) is int and 0 <= count['covered'] <= count['total']
                for count in v.values()) for v in result['coverage'].values()), 'Unexpected coverage')
    require(all(set(t) == {'path', 'content'} and isinstance(t['content'], str) for t in result['tests']),
            'Unexpected test fields')
    generated = {relative_path(t['path']): sha(t['content']) for t in result['tests']}
    require(len(generated) == len(result['tests']) and all(
        f.startswith('tests/generated/') and f.endswith('.py') for f in generated), 'Invalid test list')
    target = case['task']['path']
    patch = result['patch_diff']
    require(bool(patch) == bool(proof['source_after_sha256']) and sha(patch) == proof['patch_sha256'],
            'Unbound patch')
    require(proof['rollback_ok'] is (True if patch and not ok else None), 'Incorrect rollback record')
    if patch:
        require(patch.startswith(f'--- a/{target}\n+++ b/{target}\n') and '\n--- a/' not in patch,
                'Unexpected patch scope')
    require(len(proof['stages']) == len(result['stages']) and result['stages'], 'Missing execution proofs')
    rows = {}
    for run, item in zip(result['stages'], proof['stages']):
        require(set(run) == set('label cleanup_ok failure_kind run_id exit_code passed failed errors skipped'.split())
                and type(run['cleanup_ok']) is bool and type(run['exit_code']) is int, 'Unexpected execution fields')
        label, run_id = run['label'], run['run_id']
        require(label not in rows and run_id not in executions and run_id == item['run_id']
                and re.fullmatch('[a-f0-9]{32}', run_id), 'Duplicate or unbound test execution')
        require(all(type(run[k]) is int and run[k] >= 0 for k in ('passed', 'errors', 'failed', 'skipped')),
                'Invalid test counts')
        require(all(re.fullmatch('[0-9a-f]{64}', item[k]) for k in ('manifest_sha256', 'junit_sha256')),
                'Invalid evidence digest')
        require(item['snapshot'] == snapshot(case, label, generated, proof['source_after_sha256']),
                'Inconsistent input snapshot for ' + name + '/' + label)
        executions.add(run_id)
        rows[label] = run, item
    if ok:
        _verify_success(result, proof, rows)
    return ok


def check_records(records, cases, *, partial=False):
    require(records, 'Empty project receipt')
    names, jobs, executions = set(), set(), set()
    statuses, passed, attempted = Counter(), Counter(), Counter()
    replies = tokens = exact = unknown_usage = 0
    for row in records:
        job, proof = row['job'], row['proof']
        key = job['case_id']
        require(key in cases and key not in names and job['id'] not in jobs, 'Duplicate or unknown job')
        case = cases[key]
        ok = _check_row(job, proof, case, executions)
        names.add(key)
        jobs.add(job['id'])
        r = job['result']
        statuses[r['status']] += 1
        project = r['project']['id']
        attempted[project] += 1
        passed[project] += int(ok)
        exact += int(ok and proof['source_after_sha256'] == case['reference'][case['task']['path']])
        for call in r['calls']:
            replies += 1
            if 'total_tokens' in call['usage']:
                tokens += call['usage']['total_tokens']
            else:
                unknown_usage += 1
    require(partial or names == set(cases), 'The acceptance receipt requires all 30 targets')
    return dict(tasks=len(jobs), statuses=dict(statuses), verified=sum(passed.values()),
                by_project={k: dict(tasks=attempted[k], verified=passed[k]) for k in sorted(attempted)},
                executions=len(executions), same_source_bytes=exact, replies=replies,
                known_total_tokens=tokens, replies_without_usage=unknown_usage)


def check_rechecks(data, cases):
    primary = data['records']
    extra = data['rechecks']
    missing = {r['job']['case_id']: r['job']['id'] for r in primary if interrupted(r['job'])}
    require({r['job']['case_id'] for r in extra} == set(missing), 'Wrong recheck population')
    if not missing:
        require(data['recheck_summary'] is None, 'Unexpected recheck summary')
        return
    ids = {r['job']['id'] for r in primary}
    executions = {s['run_id'] for r in primary for s in r['proof']['stages']}
    for r in extra:
        job = r['job']
        require(job['id'] not in ids and r['original'] == missing[job['case_id']]
                and all(s['run_id'] not in executions for s in r['proof']['stages']), 'Reused primary evidence')
    require(data['recheck_summary'] == check_records(extra, cases, partial=True), 'Incorrect recheck figures')


def observation_notes(data, root=PROJECT_ROOT):
    """Check the two offline comparisons. These notes never change a downloaded job."""
    path = checked_path(root, 'evidence/p08d6-dateutil-observations.json')
    require(path.stat().st_size < 50_000, 'Oversized comparison report')
    raw = path.read_bytes().replace(b'\r\n', b'\n')
    require(sha(raw) == OBSERVATION_SHA, 'Comparison report digest mismatch')
    cases = subjects()
    jobs = {r['job']['case_id']: r for r in data['records']}
    notes = {}
    for item in strict_json(raw.decode('utf-8')):
        key = item['case_id']
        row = jobs[key]
        case = cases[key]
        module = case['task']['path']
        require(item['job_id'] == row['job']['id'] and row['job']['status'] == 'succeeded'
                and item['image'] == IMAGE and item['module'] == module, 'Unbound comparison')
        for kind, run in item['observations'].items():
            sources = dict(case['reference'])
            if kind == 'candidate':
                sources[module] = row['proof']['source_after_sha256']
            sources[item['test_file']] = sha(item['test'])
            require(run['source_sha256'] == sources[module]
                    and run['snapshot'] == context_digest((), (), sorted(sources.items())),
                    'Comparison inputs differ from the original receipt')
        notes[key] = item['note']
    return notes


def load_receipt(path=RECEIPT):
    path = checked_path(path.parent, path.name)
    digest = checked_path(path.parent, path.with_suffix('.sha256').name)
    require(path.stat().st_size <= 10_000_000 and digest.is_file() and digest.stat().st_size <= 128,
            'Missing or oversized project history')
    raw = path.read_bytes().replace(b'\r\n', b'\n')
    require(sha(raw) == digest.read_text(encoding='ascii').strip(), 'Digest mismatch')
    try:
        data = strict_json(raw.decode('utf-8'))
        cases = subjects()
        require(data['schema'] == SCHEMA and data['summary'] == check_records(data['records'], cases),
                'Inconsistent project receipt')
        check_rechecks(data, cases)
    except (AttributeError, KeyError, TypeError, IndexError, RecursionError) as exc:
        raise ValueError('Malformed project receipt') from exc
    return data
