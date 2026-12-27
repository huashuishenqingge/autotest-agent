"""Recompute the P08C-6 evidence table. This command never contacts a model or Docker."""
import argparse
from difflib import unified_diff
import hashlib
import json
from pathlib import Path
import re

from agents.repairer import context_digest
from scripts.audit_p08c1 import compare, stages
from workflow.case_catalog import (ROOT, SUITES, PUBLISHED, REPLAY_CHECKS,
                                   build_catalog, read_record, require)

EVIDENCE = ROOT / 'evidence'
RECEIPT = EVIDENCE / 'p08c6-verification.json'
MODEL = 'deepseek-flash'
IMAGE = 'sha256:fa0bf12db21a77915cb1c9c9b250978ce25ef6c27520086d14ef68a748dc89a4'
PROMPTS = {
    'boundary': ('p04-generation-v2', 'p05-repair-v2'),
    'null_type': ('p08c2-null-generation-v2', 'p08c2-null-repair-v1'),
    'exception_handling': ('p08c3-exception-generation-v2', 'p08c3-exception-repair-v2'),
}
METRICS = ('original', 'generated', 'failed_before', 'visible', 'holdout', 'final')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def hashes(files):
    return {name: hashlib.sha256(content.encode()).hexdigest() for name, content in files.items()}


def check_call(completion, metadata):
    require(completion['model'] == MODEL and metadata['thinking_mode'] == 'disabled'
            and metadata['finish_reason'] == 'stop' and metadata['usage'] == completion['usage'],
            'model, finish status or usage mismatch')
    usage = completion['usage']
    if usage is not None:
        require(all(type(usage[k]) is int and usage[k] >= 0 for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
                and usage['prompt_tokens'] + usage['completion_tokens'] == usage['total_tokens'], 'usage mismatch')


def check_candidate(candidate, proposal):
    # Only the host supplies the old-file hash and the validation outcome.
    expected = {k: v for k, v in proposal.items() if k != 'failure'}
    expected['files'] = [dict(path=f['path'], content=f['content']) for f in proposal['files']]
    require(candidate == expected, 'model reply differs from accepted proposal')


def verify_case(suite, case, private, row, replay):
    """Verify the live record against the frozen inputs and a separate replay receipt."""
    key, uid = case['id'], row['task_id']
    baseline = next(r['counts'] for r in read_record(PUBLISHED)['cases'] if r['case_id'] == key)
    generation, repair, event = row['generation'], row['repair'], row['events'][-1]
    require(key == row['case_id'] == repair['project_id'] and suite == case.get('defect_type', 'boundary')
            and row['parent_task_id'] is None and row['status'] == repair['status'] == event['phase'] == 'verified'
            and uid == generation['task_id'] == repair['task_id'] == event['task_id']
            and generation['base_revision'] == repair['base_revision'] == 'workflow-sha256:' + row['baseline']['run']['snapshot_digest']
            and 1 <= len(repair['attempts']) <= 3 and not generation['failure'], f'{key}: wrong identity or outcome')
    require(row['generation_prompt_version'] == PROMPTS[suite][0], f'{key}: generation prompt')
    check_call(row['generation_completion'], row['generation_transport_metadata'])
    check_candidate(row['generation_candidate'], generation)
    for label in ('baseline', 'full-before', 'repaired-visible'):
        coverage = row['coverage'].get(label)
        require(coverage and set(coverage['files']) == set(case['sources'])
                and all(0 <= coverage[k]['covered'] <= coverage[k]['total'] for k in ('lines', 'branches')),
                f'{key}: missing coverage {label}')

    original, source = case['original_tests'], case['sources']
    generated = {f['path']: f['content'] for f in generation['files']}
    visible = {**original, **generated}
    all_tests = {**visible, **private['holdout_tests']}
    require(generated and len(all_tests) == len(original) + len(generation['files']) + len(private['holdout_tests'])
            and all(p.startswith('tests/generated/') for p in generated), f'{key}: test inventory')
    previous = repair['reproduction']['run']
    for index, attempt in enumerate(repair['attempts'], 1):
        proposal = attempt['proposal']
        require(attempt['attempt'] == index and attempt['prompt_version'] == PROMPTS[suite][1]
                and attempt['based_on_run_id'] == proposal['based_on_run_id'] == previous['run_id']
                and attempt['input_digest'] == previous['snapshot_digest'] and proposal['task_id'] == uid
                and proposal['base_revision'] == repair['base_revision'] and not proposal['failure']
                and attempt['patch_diff'] and len(proposal['files']) == len(source)
                and hashes(source) == dict(attempt['source_hashes']) ==
                {f['path']: f['expected_sha256'] for f in proposal['files']}, f'{key}: repair proposal {index}')
        check_call(attempt['completion'], attempt['transport_metadata'])
        check_candidate(attempt['model_candidate'], proposal)
        if index < len(repair['attempts']):
            require(attempt['rollback_ok'] is True and attempt['refreshed_failure']
                    and attempt['original_regression_run'], f'{key}: missing rollback evidence')
            previous = attempt['refreshed_failure']['run']
    fixed = dict(repair['final_sources'])
    binding = event['source_binding']
    require(attempt['rollback_ok'] is None and len(fixed) == len(repair['final_sources'])
            and fixed == {f['path']: f['content'] for f in proposal['files']} and fixed != source
            and hashes(fixed) == binding['visible'] == binding['independent'], f'{key}: source mismatch')
    expected_diff = ''.join(unified_diff(source['app.py'].splitlines(keepends=True),
                                         fixed['app.py'].splitlines(keepends=True),
                                         fromfile='a/app.py', tofile='b/app.py'))
    require(attempt['patch_diff'] == expected_diff, f'{key}: displayed diff mismatch')
    inputs = {
        'baseline': (source, original), 'reference': (private['reference_sources'], visible),
        'generated_only': (source, generated), 'full_before': (source, visible),
        'repair_baseline': (source, original), 'initial_failure': (source, visible),
        'reproduction': (source, visible), 'visible': (fixed, visible), 'independent': (fixed, all_tests),
    }
    results, ids = {}, set()
    for label, stage in stages(row).items():
        src, tests = inputs[label]
        run = stage['run']
        fails = label in ('generated_only', 'full_before', 'initial_failure', 'reproduction')
        passed, failed = run['passed'], run['failed']
        expected = (failed > 0 and run['exit_code'] == 1 and (run['failure'] or {}).get('kind') == 'test_assertion'
                    if fails else passed > 0 and failed == run['exit_code'] == 0 and not run['failure'])
        require(expected and run['run_id'] not in ids and run['skipped'] == run['errors'] == 0
                and stage['cleanup_ok'] and run['snapshot_digest'] == context_digest(src.items(), tests.items()),
                f'{key}: incorrect stage {label}')
        ids.add(run['run_id'])
        results[label] = [passed, failed]
    independent = repair['independent_validation']['run']
    require(all(event['independent_run'].get(k) == v for k, v in independent.items() if k != 'artifacts')
            and replay['matched'] is True and replay['status'] == 'verified'
            and replay['checks'] == dict.fromkeys(REPLAY_CHECKS, True)
            and replay['passed_failed'] == results and replay['independent_snapshot'] == independent['snapshot_digest'],
            f'{key}: incomplete replay')
    added, before = sum(results['generated_only']), results['full_before']
    require(results['baseline'] == results['repair_baseline'] == [baseline['original'], 0]
            and before == results['initial_failure'] == results['reproduction']
            and before[1] == results['generated_only'][1] and sum(before) == baseline['original'] + added
            and results['visible'] == results['reference'] == [sum(before), 0]
            and independent['passed'] == sum(before) + baseline['holdout'], f'{key}: incomplete test counts')
    return dict(original=baseline['original'], generated=added, failed_before=before[1],
                visible=sum(before), holdout=baseline['holdout'], final=independent['passed'])


def verified_replay(directory, bundle):
    data = read_record(directory / bundle['suite'] / 'latest-summary.json')
    require(data['origin'] == 'saved real workflow replay' and data['fixture_manifest'] == bundle['fixture_manifest']
            and not data.get('feedback_child')
            and [w['case_id'] for w in data['cases']] == [w['case_id'] for w in bundle['cases']],
            'unexpected replay input or scope')
    receipts = {}
    for live, current in zip(bundle['cases'], data['cases'], strict=True):
        key = live['case_id']
        require(current['status'] == 'verified' and current['task_id'] != live['task_id']
                and current['generation_completion']['model'] == 'replay-of-saved-workflow-proposal'
                and all(a['completion']['model'] == 'replay-of-saved-workflow-proposal'
                        for a in current['repair']['attempts'])
                and current['coverage'] == live['coverage'], f'{key}: not a separate matching replay')
        ids = []
        for stage in stages(current).values():
            location = Path(stage['artifact_directory']).resolve()
            require(location.is_relative_to(directory.resolve()) and location.name == stage['run']['run_id'],
                    f'{key}: unexpected replay location')
            manifest = read_record(location / 'manifest.json')
            require(manifest['image_id'] == IMAGE and manifest['cleanup_ok'] and '--network=none' in manifest['command']
                    and read_record(location / 'run.json') == stage['run'], f'{key}: replay manifest mismatch')
            ids.append(location.name)
        receipts[key] = dict(compare(live, current), original_task_id=live['task_id'],
                             replay_task_id=current['task_id'], run_ids=ids)
    return receipts


def summarize(directory=None):
    catalog = build_catalog()
    require(catalog == read_record(PUBLISHED), 'controlled inventory has changed')
    batch = read_record(EVIDENCE / 'p08c6-inputs.json')
    require(batch['schema'] == 'p08c6-inputs-v1' and batch['mode'] == 'real' and batch['model'] == MODEL
            and batch['image_id'] == IMAGE and batch['cases'] == [r['case_id'] for r in catalog['cases']]
            and set(batch['web_task_ids']) == set(batch['cases']), 'wrong batch')
    pilot = read_record(EVIDENCE / 'p08c5-web-real.json')
    seen = {r['task_id'] for r in catalog['cases']} | {pilot['web_task']['id'], pilot['cases'][0]['task_id']}
    saved = read_record(RECEIPT)['replays'] if directory is None else {}
    report = dict(schema='p08c6-v1', model=MODEL, image_id=IMAGE, started=batch['started'],
                  batch_digest=digest(batch), bundles={}, cases=[], replays={})
    for suite, (_, loader, *_) in SUITES.items():
        inputs, private, manifest = loader()
        bundle = read_record(EVIDENCE / f'p08c6-{suite}.json')
        keys = [r['case_id'] for r in catalog['cases'] if r['suite'] == suite]
        require(bundle['schema'] == 1 and bundle['origin'] == 'real model' and not bundle.get('feedback_child')
                and bundle['model'] == MODEL and bundle['image_id'] == IMAGE and bundle['suite'] == suite
                and bundle['scope'] == 'p08c6-controlled-web-regression' and bundle['fixture_manifest'] == manifest
                and batch['started'] == bundle['started'] and batch['manifests'][suite] == manifest
                and keys == [r['case_id'] for r in bundle['cases']] == [r['case_id'] for r in bundle['web_tasks']]
                and keys == [c['id'] for c in inputs], f'{suite}: mixed or incomplete batch')
        report['bundles'][suite] = digest(bundle)
        checks = verified_replay(directory, bundle) if directory is not None else saved
        for case, task, row in zip(inputs, bundle['web_tasks'], bundle['cases'], strict=True):
            key = case['id']
            replay = checks[key]
            require(task['mode'] == 'real' and not task['cancel'] and task['status'] == 'succeeded'
                    and task['id'] == batch['web_task_ids'][key] and task['id'] not in batch['previous']
                    and task['workflow_status'] == 'verified'
                    and task['workflow_id'] == row['task_id'] == replay['original_task_id'],
                    f'{key}: missing successful real task')
            ids = [stage['run']['run_id'] for stage in stages(row).values()]
            require(len(replay['run_ids']) == len(ids) == 9 and sorted(ids) == sorted(task['container_run_ids']),
                    f'{key}: stage inventory mismatch')
            for uid in [task['id'], row['task_id'], replay['replay_task_id'], *ids, *replay['run_ids']]:
                require(re.fullmatch('[0-9a-f]{32}', uid) and uid not in seen, f'{key}: reused identity')
                seen.add(uid)
            counts = verify_case(suite, case, private[key], row, replay)
            calls = [row['generation_completion'], *(a['completion'] for a in row['repair']['attempts'])]
            report['cases'].append(dict(case_id=key, suite=suite, web_task_id=task['id'], task_id=row['task_id'],
                                        status=row['status'], calls=len(calls), attempts=len(calls)-1, **counts,
                                        known_tokens=sum(c['usage']['total_tokens'] for c in calls if c['usage']),
                                        input_tokens=sum(c['usage']['prompt_tokens'] for c in calls if c['usage']),
                                        output_tokens=sum(c['usage']['completion_tokens'] for c in calls if c['usage']),
                                        unknown_usage=sum(c['usage'] is None for c in calls),
                                        elapsed_seconds=row['elapsed_seconds']))
            report['replays'][key] = replay
    report['totals'] = {k: round(sum(row[k] for row in report['cases']), 3)
                        for k in (*METRICS, 'calls', 'attempts', 'known_tokens', 'input_tokens', 'output_tokens',
                                  'unknown_usage', 'elapsed_seconds')}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replays', type=Path, help='parent of the three local offline replay directories')
    parser.add_argument('--export', type=Path, help='write a new receipt, never overwrite')
    args = parser.parse_args()
    if args.export and not args.replays:
        parser.error('--export requires separate local --replays')
    try:
        report = summarize(args.replays)
        if args.replays is None:
            require(report == read_record(RECEIPT), 'saved receipt differs from recomputed totals or evidence')
        if args.export:
            with args.export.open('x', encoding='utf-8', newline='\n') as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
                f.write('\n')
        print(json.dumps(report['totals']))
    except (KeyError, OSError, ValueError, IndexError, TypeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
