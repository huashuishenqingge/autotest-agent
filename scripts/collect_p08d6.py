"""Check local HTTP exports against the container artifacts before publishing a receipt."""
import argparse
from dataclasses import asdict
import difflib
import json
from pathlib import Path

from execution.docker_runner import docker_command
from execution.results import classify_result
from experiments.runtime_v2 import IMAGE
from scripts.verify_p08d6 import DATA, RECHECKS
from web.project_receipt import (RECEIPT, SCHEMA, canonical_digest, check_records,
                                 check_rechecks, interrupted, require, sha, subjects)
from web.projects import load_inputs, public_run
from workflow.state import Policy


def stage_proof(folder, public, case, generated):
    run_id = public['run_id']
    roots = list(folder.glob('**/' + run_id + '/run.json'))
    require(len(roots) == 1, 'Missing or duplicate execution')
    root = roots[0].parent
    saved = json.loads(roots[0].read_bytes())
    command_file = (root/'manifest.json').read_bytes()
    meta = json.loads(command_file)
    xml = (root/'junit.xml').read_bytes()
    command = meta['command']
    policy = Policy(max_fix_attempts=1)
    targets = ()
    if public['label'] == 'baseline':
        targets = tuple(p for p in case['original_tests'] if
                        Path(p).name.startswith('test_') or p.endswith('_test.py'))
    if public['label'] == 'generated-only':
        targets = tuple(t['path'] for t in generated)
    mount = Path(command[18].removeprefix('type=bind,src=').removesuffix(',dst=/workspace,readonly'))
    require(command == docker_command(mount, 'autotest-' + run_id, IMAGE, policy, test_targets=targets),
            'Unexpected execution command')
    require(meta['policy'] == asdict(policy) and meta['image_id'] == IMAGE and meta['project_id'] == case['id']
            and meta['cleanup_ok'] == public['cleanup_ok'], 'Wrong image, project, cleanup or budget')
    from agents.repairer import context_digest
    digest = context_digest((), (), meta['files'])
    require(digest == saved['snapshot_digest'], 'Unexpected stage inventory')
    actual = classify_result(run_id, digest, saved['exit_code'], xml,
                             timed_out=(saved.get('failure') or {}).get('kind') == 'timeout',
                             image_id=IMAGE, manifest=meta['files'], test_targets=targets)
    for name in ('run_id', 'passed', 'failed', 'errors', 'skipped', 'exit_code'):
        require(public[name] == saved[name] == getattr(actual, name), 'JUnit or output count mismatch')
    require((actual.failure.kind.value if actual.failure else None) == public['failure_kind']
            == (saved.get('failure') or {}).get('kind'), 'Execution classification mismatch')
    return dict(run_id=run_id, snapshot=digest, manifest_sha256=sha(command_file), junit_sha256=sha(xml))


def collect_record(download, case, row, data=DATA):
    job = json.loads(download.read_bytes())
    require(download.stem == job['case_id'] == row['case']['id'], 'Download name differs from task')
    run = job['id']
    folder = data / 'project-runs' / run
    raw = (folder/'experiment.json').read_bytes()
    report = json.loads(raw)
    public = public_run(report, case['project'], case['task'])
    require(public == job['result'] and run == report['run_id'], 'Unbound public projection')
    require(len(report['rounds']) <= 1, 'Multiple generation rounds')
    repair = report.get('repair') or {}
    require(len(repair.get('attempts', ())) <= 1, 'Multiple patch attempts')
    after = rollback_ok = None
    if public['patch_diff']:
        attempt = repair['attempts'][0]
        require(attempt['based_on_run_id'] == repair['reproduction']['run']['run_id'],
                'Proposal not bound to reproduced failure')
        files = attempt['proposal']['files']
        path = case['task']['path']
        require(len(files) == 1 and files[0]['path'] == path, 'Changed more than the selected module')
        before = row['case']['sources'][path]
        proposed = files[0]['content']
        diff = ''.join(difflib.unified_diff(before.splitlines(True), proposed.splitlines(True),
                                            fromfile='a/'+path, tofile='b/'+path))
        require(diff == public['patch_diff'] and files[0]['expected_sha256'] == sha(before), 'Patch differs')
        after = sha(proposed)
        if public['status'] == 'verified':
            expected = dict(row['case']['sources'], **{path: proposed})
            require(dict(repair['final_sources']) == expected, 'Verified sources differ')
        else:
            rollback_ok = attempt.get('rollback_ok')
            require(rollback_ok is True and repair.get('final_sources') is None,
                    'Unverified patch lacks successful rollback')
    stages = [stage_proof(folder, stage, row['case'], public['tests']) for stage in public['stages']]
    fields = ('first_run_id', 'second_run_id', 'first_junit_sha256', 'second_junit_sha256', 'reason', 'matched')
    comparisons = [{k: check[k] for k in fields} for check in repair.get('reproduction_checks', [])]
    proof = dict(download_sha256=canonical_digest(job), experiment_sha256=sha(raw), stages=stages,
                 comparisons=comparisons, source_after_sha256=after, patch_sha256=sha(public['patch_diff']),
                 rollback_ok=rollback_ok)
    return dict(job=job, proof=proof)


def collect(*, partial=False):
    reviewed, cases = load_inputs(), subjects()
    records = []
    for name in sorted(cases):
        path = DATA/'downloads'/(name+'.json')
        if partial and not path.is_file():
            continue
        records.append(collect_record(path, cases[name], reviewed[name][0]))
    summary = check_records(records, cases, partial=partial)
    payload = dict(schema=SCHEMA, summary=summary, records=records)
    if not partial:
        extra = []
        for row in records:
            if interrupted(row['job']):
                name = row['job']['case_id']
                path = RECHECKS/'downloads'/(name+'.json')
                item = collect_record(path, cases[name], reviewed[name][0], data=RECHECKS)
                extra.append(dict(item, original=row['job']['id']))
        payload.update(rechecks=extra, recheck_summary=check_records(extra, cases, partial=True) if extra else None)
        check_rechecks(payload, cases)
    return payload


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument('--partial', action='store_true', help='validate available records only, no output file')
    flags.add_argument('--write', action='store_true', help='create the complete, new public receipt exactly once')
    args = parser.parse_args()
    results = collect(partial=args.partial)
    if args.write:
        digest = RECEIPT.with_suffix('.sha256')
        if digest.exists():
            raise ValueError('Refusing to replace the published project digest')
        with RECEIPT.open('x', encoding='utf-8', newline='\n') as file:
            json.dump(results, file, ensure_ascii=False, indent=2)
            file.write('\n')
        with digest.open('x', encoding='ascii', newline='\n') as file:
            file.write(sha(RECEIPT.read_bytes()) + '\n')
    elif not args.partial:
        require(json.loads(RECEIPT.read_bytes()) == results, 'Public receipt differs from local records')
    print(json.dumps(results['summary'], indent=2))
