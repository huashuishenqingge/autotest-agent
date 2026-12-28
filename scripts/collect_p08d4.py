"""Recheck local JUnit and manifest evidence before producing a portable D4 receipt."""
import argparse
import ast
import json
from pathlib import Path

from agents.repairer import context_digest
from execution.docker_runner import ExecutionResult
from execution.results import classify_result
from experiments.context import build_messages, encoded, SCOPED_GENERATION_SYSTEM
from experiments.functions import locate_function, replace_function
from experiments.recheck import ARTIFACTS, IDS, load_inputs, sha, validate_controls
from experiments.recheck_prompts import SCOPE, VERSION
from experiments.runtime_v2 import IMAGE
from experiments.scoped import SYSTEM as FIX_SYSTEM
from repair.fixtures import PROJECT_ROOT
from repair.reproduction import ReproductionGate
from repository.project_info import read_project_info
from scripts.audit_p08d4 import EVIDENCE, audit, classify_stop, history, proposal_digest, subject
from scripts.recheck_p08d4 import MODEL, slot, weekday_matrix
from workflow.state import GenerateInput, Policy, RepairInput, Repository


def review_difference(name, reference, actual):
    """Record a post-run comparison, never a rule for accepting future repairs."""
    if reference == actual:
        return 'reference_bytes'
    reviewed = {
        'dateutil_relativedelta___eq': (
            '(not n1 or n1 == 1) and (not n2 or n2 == 1)',
            '(n1 == 1 or not n1) and (n2 == 1 or not n2)', 'weekday_order'),
        'v4_dateutil_parsererror___str': (
            'except (TypeError, IndexError):', 'except (IndexError, TypeError):', 'exception_order'),
    }
    if name in reviewed:
        before, after, category = reviewed[name]
        if reference.count(before) == 1 and reference.replace(before, after) == actual:
            return category
    return 'unreviewed'


def inspect_patch(task, change, final):
    case = task['case']
    path, name = case['target']
    if (change['path'], change['qualified_name']) != (path, name):
        raise ValueError('Wrong function')
    code = replace_function(case['sources'][path], name, change['content'])
    if final != {**case['sources'], path: code}:
        raise ValueError('Unexpected final workspace')
    reference = task['validation']['reference_sources'][path]
    def syntax(text):
        return ast.dump(locate_function(text, name)['node'])
    return dict(source_sha256=sha(code), same_bytes=code == reference, same_ast=syntax(code) == syntax(reference),
                reviewer_basis=review_difference(case.get('id'), reference, code))


def read_stage(base, result, observed=None):
    directory = Path(result['artifact_directory']).resolve(strict=True)
    saved = result['run']
    manifest = json.loads((directory / 'manifest.json').read_bytes())
    command = manifest['command']
    if (not directory.is_relative_to(base.resolve()) or directory.name != saved['run_id']
            or json.loads((directory / 'run.json').read_bytes()) != saved
            or not (result['cleanup_ok'] and manifest['cleanup_ok']) or manifest['image_id'] != IMAGE
            or not {'--network=none', '--read-only', '--cap-drop=ALL', '--user=65534:65534'} <= set(command)
            or context_digest((), (), manifest['files']) != saved['snapshot_digest']):
        raise ValueError('Execution receipt mismatch: ' + directory.name)
    xml = (directory / 'junit.xml').read_bytes()
    targets = json.loads(command[-1]) if command[-1].startswith('[') else []
    run = classify_result(saved['run_id'], saved['snapshot_digest'], saved['exit_code'], xml,
                          timed_out=saved['exit_code'] == 124, image_id=IMAGE,
                          manifest=manifest['files'], test_targets=targets)
    keys = ('run_id', 'snapshot_digest', 'passed', 'failed', 'errors', 'skipped', 'exit_code')
    kind = run.failure.kind.value if run.failure else None
    if (any(saved[k] != getattr(run, k) for k in keys)
            or kind != (saved['failure'] or {}).get('kind') or run.has_unapproved_skips):
        raise ValueError('JUnit does not support recorded counts or outcome')
    if observed is not None:
        observed[run.run_id] = ExecutionResult(run, str(directory), True)
    return dict({k: saved[k] for k in keys}, kind=kind, junit_sha256=sha(xml),
                targets_sha256=sha(json.dumps(sorted(targets))))


def reconstruct_messages(case, docs, report, number, observed):
    """Use only visible files and failures to reconstruct the actual wire inputs."""
    first, = report['rounds']
    sources = tuple(case['sources'].items())
    tests = dict(case['original_tests'])
    def repository():
        return Repository(case['id'], report['input_revision'], tuple(case['sources']), tuple(tests))
    policy = Policy(max_fix_attempts=1)
    requirements = tuple(case['requirements'])
    gen = GenerateInput(first['task_id'], repository(), policy, requirements, sources)
    messages, _ = build_messages(gen, requirements, case['target'], tuple(tests.items()),
                                  SCOPED_GENERATION_SYSTEM, project_info=docs, recheck_attempt=number)
    if case['id'] == IDS[6] and number == 1:
        # This historical generation predated the duplicate basename fix.
        payload = json.loads(messages[1]['content'])
        payload['output_template']['files'][0]['path'] = 'tests/generated/test_regression.py'
        messages[1]['content'] = encoded(payload)
    yield messages
    repair = report.get('repair')
    if not repair or not repair['attempts']:
        return
    tests.update((f['path'], f['content']) for f in first['generation']['files'])
    prior = observed[first['full_run']['run']['run_id']]
    initial = observed[repair['initial_failure']['run']['run_id']]
    repeat = observed[repair['reproduction']['run']['run_id']]
    gate = ReproductionGate(initial, prior.run.snapshot_digest, tests)
    if (not gate.matches(prior, 'full_before') or not gate.matches(repeat, 'repeat')
            or gate.checks != repair['reproduction_checks']):
        raise ValueError('Cannot reproduce the failure identity from visible JUnit')
    request = RepairInput(first['task_id'], repository(), policy, repeat.run, 1, sources, '')
    messages, _ = build_messages(request, requirements, case['target'], tuple(tests.items()),
                                  FIX_SYSTEM, project_info=docs, repair=True, recheck_attempt=number,
                                  failure_evidence=gate.latest.excerpts())
    yield messages


def read_calls(base, report, replay):
    stages = report['rounds'] + (report.get('repair') or {}).get('attempts', [])
    calls = []
    for i, record in enumerate(stages, start=1):
        audit = record['context_audit']
        completion = record.get('completion')
        if not audit or audit['version'] != VERSION or audit['characters'] > 16000:
            raise ValueError('Unexpected prompt or length')
        if replay:
            if completion['model'] != 'replay-saved-proposal' or completion['usage'] is not None:
                raise ValueError('Replay must have no real requests')
            continue
        receipt = json.loads((base / f'call-{i}.json').read_bytes())
        if (receipt['prompt_sha256'] != audit['prompt_sha256'] or receipt['model'] != MODEL
                or receipt['transport'] != record['transport_metadata']
                or (completion and (completion['usage'] != receipt['transport']['usage']
                                    or completion['model'] != receipt['returned_model']))):
            raise ValueError('Call receipt mismatch')
        calls.append(dict(receipt, characters=audit['characters'],
                          parsed_sha256=proposal_digest(record['model_candidate']),
                          project_files=audit['project_info']['selected']))
    if len(calls) != len(list(base.glob('call-*.json'))):
        raise ValueError('Unaccounted request receipt')
    return calls


def collect_attempt(task, number, replay=False, replay_root=None):
    name = task['case']['id']
    folder = replay_root or ARTIFACTS / (('replay-' if replay else 'attempt-') + str(number))
    base = folder / slot(name)
    file = base / 'experiment.json'
    raw = file.read_bytes()
    report = json.loads(raw)
    if (report['scope'] != SCOPE or report['group'] != 'B1' or report['case_id'] != name
            or report['image_id'] != IMAGE or report['run_id'] != slot(name)):
        raise ValueError('Mismatched targeted report')
    observed = {}
    stages = {e['label']: read_stage(base, e['result'], observed) for e in report['executions']}
    calls = read_calls(base, report, replay)
    item = dict(number=number, status=report['status'], report_sha256=sha(raw), stages=stages, calls=calls)
    if report['rounds']:
        generation, = report['rounds']
        item['generation'] = generation['model_candidate']
        if not generation['generation']['failure']:
            files = [{k: f[k] for k in ('path', 'content')} for f in generation['generation']['files']]
            if files != item['generation']['files']:
                raise ValueError('Applied tests differ from the model proposal')
    repair = report.get('repair')
    if repair:
        session, = (base / 'repair').glob('*/repair.json')
        if json.loads(session.read_bytes()) != repair:
            raise ValueError('Detached repair report mismatch')
        for label in ('baseline', 'initial_failure', 'reproduction', 'independent_validation'):
            if repair[label]:
                stages['repair_' + label] = read_stage(base, repair[label], observed)
        item['comparisons'] = repair.get('reproduction_checks', [])
        if repair['attempts']:
            attempt, = repair['attempts']
            item['repair'] = attempt['model_candidate']
            for label in ('visible_run', 'original_regression_run', 'refreshed_failure'):
                if attempt[label]:
                    stages[label] = read_stage(base, attempt[label])
        if report['status'] == 'verified':
            change, = item['repair']['replacements']
            item['patch'] = inspect_patch(task, change, dict(repair['final_sources']))
            if (attempt['proposal']['files'][0]['content'] != dict(repair['final_sources'])[change['path']]
                    or not report['coverage'].get('repaired-visible')):
                raise ValueError('Missing accepted proposal or coverage')
    if len(list(base.rglob('run.json'))) != len(stages):
        raise ValueError('Unaccounted execution in ' + str(base))
    project = task['provenance']['task']['project_id']
    docs = read_project_info(PROJECT_ROOT / 'reference/p08' / project)
    prompts = reconstruct_messages(task['case'], docs, report, number, observed)
    records = report['rounds'] + (repair or {}).get('attempts', [])
    for messages, row in zip(prompts, records, strict=True):
        if ('p08_holdout' in messages[1]['content']
                or sha(encoded(messages)) != row['context_audit']['prompt_sha256']):
            raise ValueError('Cannot reproduce request using approved visible inputs only')
    item['reason'] = classify_stop(report['status'], stages)
    return item


def collect():
    tasks = load_inputs()
    controls = validate_controls(ARTIFACTS / 'controls-01', tasks)
    rejected = validate_controls(ARTIFACTS / 'old-patch', {IDS[0]: tasks[IDS[0]]}, versions=('rejected',))
    matrix = validate_controls(ARTIFACTS / 'weekdays', weekday_matrix(tasks[IDS[0]]),
                               versions=('reference', 'repaired'))
    evidence = dict(schema='p08d4-recheck-v1', scope=SCOPE, image=IMAGE, model=MODEL,
                    rejected_control=rejected[IDS[0]]['rejected'], weekday_matrix=matrix[IDS[0]],
                    diagnostics=[], cases={})
    old = history()
    for name in IDS:
        case = subject(name)
        attempts = [collect_attempt(tasks[name], n) for n in (1, 2, 3)
                    if (ARTIFACTS / f'attempt-{n}' / slot(name)).exists()]
        for attempt in attempts:
            for label, stage in attempt['stages'].items():
                if stage['exit_code'] != 125:
                    continue
                section = {'reference-1': 'reference', 'visible_run': 'visible'}[label]
                base = ARTIFACTS / f'recheck-{section}-{slot(name)}'
                record, = base.glob('*/run.json')
                result = dict(run=json.loads(record.read_bytes()), artifact_directory=str(record.parent),
                              cleanup_ok=True)
                evidence['diagnostics'].append(dict(case=name, attempt=attempt['number'], stage=label,
                                                    **read_stage(base, result)))
        number = attempts[-1]['number']
        replays = [collect_attempt(tasks[name], number, replay=True)]
        extra = sorted(ARTIFACTS.glob(f'replay-{number}-extra-*'), key=lambda f: int(f.name.split('-')[-1]))
        for folder in extra:
            if (folder / slot(name)).exists():
                replays.append(collect_attempt(tasks[name], number, replay=True, replay_root=folder))
        evidence['cases'][name] = dict(project=case['project'], target=case['target'], category=case['category'],
                                       history=old[name], extra_sha256=case['extra'], controls=controls[name],
                                       attempts=attempts, interrupted_replays=replays[:-1], replay=replays[-1])
    evidence['summary'] = audit(evidence)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--export', action='store_true', help='Create a receipt once. Never overwrite a report.')
    args = parser.parse_args()
    receipt = collect()
    if args.export:
        with EVIDENCE.open('x', encoding='utf-8', newline='\n') as out:
            json.dump(receipt, out, ensure_ascii=False, indent=2)
            out.write('\n')
    elif receipt != json.loads(EVIDENCE.read_bytes()):
        raise SystemExit('Local execution records differ from the portable receipt')
    print(json.dumps(receipt['summary'], indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
