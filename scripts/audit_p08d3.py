"""Read-only comparison on the original V2 repair evidence. Never submits a patch."""
from collections import Counter
import hashlib
import json

from agents.repairer import context_digest
from execution.docker_runner import ExecutionResult
from execution.proposals import checked_path
from execution.results import classify_result
from experiments.runtime_v2 import IMAGE
from repair.fixtures import PROJECT_ROOT
from repair.reproduction import ReproductionGate, VERSION
from repair.session import _signature
from scripts.audit_p08c1_history import checked
from web.experiments import dataset
from workflow.state import Failure, FailureKind, TestRun


def _local(name):
    return checked_path(PROJECT_ROOT, name)


def _run(data, saved, tests, seen):
    historical = saved['run']
    uid = historical['run_id']
    ref = data.runs[uid]
    path = _local(ref['artifact_directory'])
    raw = checked(path/'junit.xml', ref['junit_sha256'])
    manifest = json.loads(checked(path/'manifest.json', ref['actual_manifest_sha256']))
    digest = context_digest((), (), manifest['files'])
    if (uid in seen or uid != path.name or not ref['snapshot_manifest_verified']
            or manifest['image_id'] != IMAGE or '--network=none' not in manifest['command']
            or manifest['command'][-1].startswith('[')
            or not (manifest['cleanup_ok'] and saved['cleanup_ok'] and ref['cleanup_ok'])
            or digest != historical['snapshot_digest'] or digest != ref['snapshot_digest']
            or json.loads((path/'run.json').read_bytes()) != historical
            or historical['failure']['kind'] != ref['failure_kind']
            or not tests.items() <= dict(manifest['files']).items()):
        raise ValueError(f'Invalid original run binding: {uid}')
    seen.add(uid)
    current = classify_result(uid, digest, ref['exit_code'], raw, image_id=IMAGE, manifest=manifest['files'])
    for key in ('exit_code', 'passed', 'failed', 'errors', 'skipped'):
        if getattr(current, key) != ref[key] or ref[key] != historical[key]:
            raise ValueError(f'Count mismatch: {uid}')
    # Only the frozen signature reads this original classification. Never
    # reconstruct a current approved exception from serialized skip counters.
    original = TestRun(**dict(historical, failure=Failure(FailureKind(ref['failure_kind']), 'historical')))
    return ExecutionResult(current, str(path), True), ExecutionResult(original, str(path), True)


def audit():
    data = dataset()
    seen, cases = set(), []
    reasons, rules = Counter(), Counter()
    for row in data.rows:
        if not row['repair']:
            continue
        slot = row['slot_id']
        detail = json.loads(checked(_local(row['result_path']), row['result_sha256']))
        ref, = row['detached_repair_evidence']
        repair = json.loads(checked(_local(ref['path']), ref['sha256']))
        if (detail['run_id'] != slot or detail['status'] != row['status'] or detail['repair'] != repair
                or detail['scope'] != 'P08B V2 frozen formal experiment'):
            raise ValueError(f'Invalid repair binding: {slot}')
        tests = {f['path']: f['content'] for stage in detail['rounds'] for f in stage['generation']['files']}
        hashes = {p: hashlib.sha256(t.encode()).hexdigest() for p, t in tests.items()}
        if not hashes or hashes != {f['path']: f['sha256'] for f in data.tests[slot]}:
            raise ValueError(f'Generated tests differ: {slot}')
        full, _ = _run(data, detail['rounds'][-1]['full_run'], hashes, seen)
        initial, original = _run(data, repair['initial_failure'], hashes, seen)
        repeat, old_repeat = _run(data, repair['reproduction'], hashes, seen)
        strict = _signature(original) == _signature(old_repeat)
        if strict != (row['status'] == 'verified'):
            raise ValueError(f'Original reproduction outcome differs: {slot}')
        gate = ReproductionGate(initial, full.run.snapshot_digest, tests)
        gate.matches(full, 'full_before')
        gate.matches(repeat, 'repeat')
        for attempt in repair['attempts']:
            if attempt['refreshed_failure']:
                refreshed, _ = _run(data, attempt['refreshed_failure'], hashes, seen)
                gate.matches(refreshed, 'after_rollback')
        for check in gate.checks:
            for side in ('first', 'second'):
                captured = check[side+'_junit_sha256']
                if captured and data.runs[check[side+'_run_id']]['junit_sha256'] != captured:
                    raise ValueError(f'Evidence changed during audit: {slot}')
        reasons.update(item['reason'] for item in gate.checks)
        rules.update(gate.checks[1]['rules'])
        decision = next((c['reason'] for c in gate.checks if not c['matched']), gate.checks[1]['reason'])
        cases.append({'index': row['index'], 'slot_id': slot, 'original_status': row['status'],
                      'result': decision, 'checks': len(gate.checks), 'repeat_rules': gate.checks[1]['rules'],
                      'checks_sha256': hashlib.sha256(json.dumps(gate.checks, sort_keys=True).encode()).hexdigest()})
    return {'version': VERSION, 'scope': 'Read-only comparison, no reclassification of V2 outcomes or model calls.',
            'total_slots': len(data.rows), 'reviewed_slots': len(cases), 'executions': len(seen),
            'slot_counts': dict(Counter(c['result'] for c in cases)), 'comparison_counts': dict(reasons),
            'repeat_failure_counts': dict(rules), 'cases': cases}


if __name__ == '__main__':
    result = audit()
    print(json.dumps({k: v for k, v in result.items() if k != 'cases'}, indent=2))
    expected = json.loads((PROJECT_ROOT/'evidence/p08d3-reproduction.json').read_bytes())['history']
    if result != expected:
        raise SystemExit('Recomputed reproduction evidence differs from the P08D-3 receipt.')
