"""Run the P08D-3 controls in the pinned offline image. CLI uses saved proposals only."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import tempfile

from execution.docker_runner import run_tests
from models.adapter import Completion
from repair.fixtures import PROJECT_ROOT, write_files
from repair.reproduction import VERSION, compare, observe
from scripts.audit_p08c1 import stages
from scripts.audit_p08c6 import IMAGE
from workflow.orchestrator import WorkflowReplayClient, load_null_type_cases, run_case
from workflow.state import Repository

CASE = 'null_preserve_falsy'
TEST_DIGEST = 'fd3207126d85570ef8563a19e9433614c6a5c6bbb69d282370f58a18c154fa23'
POSITIVE = '''import uuid
from sample import convert

def test_identity():
    value = uuid.uuid4()
    result = convert(value)
    assert result is value

def test_type():
    value = uuid.uuid4()
    result = convert(value)
    assert isinstance(result, uuid.UUID)

def test_not_string():
    value = uuid.uuid4()
    result = convert(value)
    assert not isinstance(result, str)

def test_genexpr():
    assert all(x > 0 for x in [0])

def test_exact():
    assert convert(None) is None
'''
NEGATIVE = {
    'business_id': "assert convert(uuid.uuid4()) == 'expected-id'",
    'integer': "assert uuid.uuid4().int == -1",
    'hex_value': "assert hex(uuid.uuid4().int) == '0x0'",
}


def _saved(file):
    doc = json.loads((PROJECT_ROOT/'evidence'/file).read_bytes())
    row, = [r for r in doc['cases'] if r['case_id'] == CASE]
    if doc['image_id'] != IMAGE:
        raise ValueError('unexpected P08C-2 image')
    return row


class SavedTests:
    """Reuse only the original test proposal. Every other gate runs from scratch."""
    def __init__(self, repair):
        self.repair = repair
        self.config = getattr(repair, 'config', None)
        self.last_metadata = None
        self.used = False

    def complete(self, messages):
        request = json.loads(messages[1]['content'])
        if 'sources' in request:
            if not self.used:
                raise ValueError('repair requested before generation')
            completion = self.repair.complete(messages)
            self.last_metadata = getattr(self.repair, 'last_metadata', None)
            return completion
        original = _saved('p08c2-first-run.json')
        proposal = original['generation']
        file, = proposal['files']
        if (self.used or original['status'] != 'repair_not_reproducible'
                or proposal['base_revision'] != request['base_revision']
                or file['path'] != 'tests/generated/test_choose_limit.py'
                or hashlib.sha256(file['content'].encode()).hexdigest() != TEST_DIGEST):
            raise ValueError('original generated test or input mismatch')
        self.used = True
        payload = dict(task_id=request['task_id'], base_revision=request['base_revision'],
                       rationale=proposal['rationale'], files=[dict(path=file['path'], content=file['content'])])
        return Completion(json.dumps(payload), 'replay-p08c2-first-generation', None)

    def ensure_safe(self, value):
        check = getattr(self.repair, 'ensure_safe', None)
        if check:
            check(value)


def check_workflow(directory, repair_client):
    cases, private, _ = load_null_type_cases()
    case, = [c for c in cases if c['id'] == CASE]
    result = run_case(case, private[CASE], client=SavedTests(repair_client),
                      image_id=IMAGE, artifact_root=directory)
    record = json.loads((directory/result['task_id']/'workflow.json').read_bytes())
    if record != json.loads(json.dumps(result)):
        raise ValueError('persisted workflow differs from the returned result')
    if record['status'] != 'verified':
        raise ValueError(f"{record['task_id']}: {record['status']}")
    old = _saved('p08c2-first-run.json')
    if (record['generation']['files'] != old['generation']['files']
            or record['full_before']['run']['snapshot_digest'] != old['full_before']['run']['snapshot_digest']):
        raise ValueError('case evidence changed')
    repair = record['repair']
    if (not all(c['matched'] for c in repair['reproduction_checks'])
            or [c['stage'] for c in repair['reproduction_checks'][:2]] != ['full_before', 'repeat']
            or not any('object_address' in c['rules'] for c in repair['reproduction_checks'])
            or repair['attempts'][0]['based_on_run_id'] != repair['reproduction']['run']['run_id']):
        raise ValueError('reproduction or latest failure binding mismatch')
    for step in stages(record).values():
        folder = Path(step['artifact_directory'])
        manifest = json.loads((folder/'manifest.json').read_bytes())
        if (not step['cleanup_ok'] or not manifest['cleanup_ok'] or manifest['image_id'] != IMAGE
                or '--network=none' not in manifest['command'] or step['run']['skipped']
                or json.loads((folder/'run.json').read_bytes()) != step['run']):
            raise ValueError('run evidence missing or inconsistent')
    return record


def controls(directory):
    inputs = {'dynamic': POSITIVE}
    for key, check in NEGATIVE.items():
        inputs[key] = f'import uuid\nfrom sample import convert\n\ndef test_id():\n    {check}\n'
    results = {}
    for key, source in inputs.items():
        tests = {'test_sample.py': source}
        repo = Repository(key, VERSION, ('sample.py',), tuple(tests))
        with tempfile.TemporaryDirectory(prefix='autotest-d3-') as folder:
            write_files(Path(folder), {'sample.py': 'def convert(value): return str(value)\n', **tests})
            runs = [run_tests(Path(folder), repo, image_id=IMAGE, artifact_root=directory/key) for _ in range(2)]
        check = compare(observe(runs[0]), observe(runs[1]), tests)
        if key == 'dynamic':
            if not check['matched'] or check['rules'] != {'exact': 1, 'uuid4': 3, 'object_address': 1}:
                raise ValueError(f'{key}: {check}')
        elif check['matched'] or check['reason'] != 'assertion_changed':
            raise ValueError(f'{key}: {check}')
        results[key] = dict(check=check, runs=[asdict(r) for r in runs])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, required=True)
    args = parser.parse_args()
    directory = args.artifacts.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    result = controls(directory)
    record = check_workflow(directory/'case', WorkflowReplayClient(_saved('p08c2-null-type.json')))
    summary = {'schema': VERSION, 'model_calls': 0, 'controls': result, 'workflow': record['task_id']}
    (directory/'verification.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print('Controls:', {k: item['check']['reason'] for k, item in result.items()})
    print(CASE, record['status'], record['task_id'], 'model calls: 0')


if __name__ == '__main__':
    main()
