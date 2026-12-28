"""Explicitly run, never overwrite, a selected P08D-4 control, live or offline batch."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from threading import Lock
import uuid

from execution.docker_runner import run_tests
from experiments.context import encoded
from experiments.functions import replace_function
from experiments.recheck import ARTIFACTS, EXTRA, IDS, load_inputs, run_controls, sha, validate_controls
from experiments.recheck_prompts import SCOPE
from experiments.runner import _write_support, run_experiment
from experiments.runtime_v2 import IMAGE
from models.adapter import Budget, Completion, Config, ModelClient
from repair.fixtures import PROJECT_ROOT, write_files
from repository.project_info import read_project_info
from workflow.state import Repository

MODEL = 'deepseek-flash'
NETWORK = Lock()


def checked_config(config):
    if config.base_url != 'https://api.llm.ustc.edu.cn/v1':
        raise ValueError('The directed experiment is limited to USTC')
    return replace(config, model=MODEL)


class RecordedClient(ModelClient):
    """Use the project ledger. Keep local receipts even if a later stage stops."""
    def __init__(self, config, budget, directory):
        super().__init__(config, budget, thinking_mode='disabled')
        self.directory = directory
        self.calls = 0

    def complete(self, messages):
        payload = json.loads(messages[1]['content'])
        if self.calls >= 2 or (self.calls == 1) != ('based_on_run_id' in payload):
            raise ValueError('Out of order B1 request')
        if ('p08_holdout' in messages[1]['content'] or not payload.get('project_context')
                or not payload.get('usage_notes') or not payload.get('output_template')):
            raise ValueError('Missing project notes or unexpected private context')
        self.calls += 1
        receipt = {'model': self.config.model, 'prompt_sha256': sha(encoded(messages))}
        with (self.directory / f'call-{self.calls}.json').open('x', encoding='utf-8') as output:
            try:
                with NETWORK:
                    response = super().complete(messages)
                receipt.update(reply_sha256=sha(response.content), returned_model=response.model)
                return response
            finally:
                receipt['transport'] = self.last_metadata
                self.ensure_safe(receipt)
                json.dump(receipt, output, indent=2)


class SavedClient:
    """No credentials, HTTP, ledger, prompts to a model or changes to proposal code."""
    def __init__(self, candidates):
        self.candidates = list(candidates)

    def complete(self, messages):
        payload = json.loads(messages[1]['content'])
        if not self.candidates:
            raise ValueError('No matching saved proposal')
        candidate = dict(self.candidates.pop(0))
        if (candidate['base_revision'] != payload['base_revision']
                or ('based_on_run_id' in candidate) != ('based_on_run_id' in payload)):
            raise ValueError('Replay input or stage changed')
        candidate['task_id'] = payload['task_id']
        if 'based_on_run_id' in candidate:
            candidate['based_on_run_id'] = payload['based_on_run_id']
        return Completion(encoded(candidate), 'replay-saved-proposal', None)


def slot(name):
    return f'{IDS.index(name) + 1:02d}'


def saved_report(root, name, attempt):
    report = json.loads((root / f'attempt-{attempt}' / slot(name) / 'experiment.json').read_bytes())
    if report['case_id'] != name or report['scope'] != SCOPE or report['group'] != 'B1':
        raise ValueError('Unrelated saved run')
    return report


def check_attempt(root, name, attempt):
    if attempt not in (1, 2, 3) or (root / f'attempt-{attempt}' / slot(name)).exists():
        raise ValueError('Attempt exhausted or already reserved')
    for n in range(1, attempt):
        if saved_report(root, name, n)['status'] == 'verified':
            raise ValueError('Do not repeat a successful task')


def next_replay(root, name, attempt, recover):
    """Only an explicit offline recovery can follow a missing execution report."""
    parent = root / f'replay-{attempt}'
    directory = parent
    index = 0
    while (directory / slot(name)).exists():
        if not recover:
            raise ValueError('Replay is already reserved')
        previous = directory / slot(name)
        report = json.loads((previous / 'experiment.json').read_bytes())
        lost = [p for p in previous.rglob('run.json') if json.loads(p.read_bytes())['exit_code'] in (124, 125)]
        if (report['case_id'] != name or report['group'] != 'B1' or report['scope'] != SCOPE
                or report['status'] == 'verified' or not lost or list(previous.glob('call-*.json'))):
            raise ValueError('Only an interrupted offline replay can be recovered')
        index += 1
        directory = root / (parent.name + f'-extra-{index}')
    if recover and index == 0:
        raise ValueError('No interrupted replay')
    return directory


def execute(task, client, folder, attempt=1):
    project = task['provenance']['task']['project_id']
    return run_experiment(task['case'], task['validation'], group='B1', client=client, scope=SCOPE,
                          project_info=read_project_info(PROJECT_ROOT / 'reference/p08' / project),
                          image_id=IMAGE, artifact_root=folder, run_id=slot(task['case']['id']),
                          recheck_attempt=attempt)


def repeat_interrupted_stage(task, attempt):
    """Diagnostic only. The same file set must reproduce the lost execution digest."""
    case = task['case']
    name = case['id']
    old = saved_report(ARTIFACTS, name, attempt)
    if old['status'] == 'invalid_test_oracle':
        source = task['validation']['reference_sources']
        lost = old['rounds'][0]['reference']
        stage = 'reference'
    elif old['status'] == 'repair_patch_execution_failed':
        item, = old['repair']['attempts']
        change, = item['model_candidate']['replacements']
        path, qualified = case['target']
        source = dict(case['sources'])
        source[path] = replace_function(source[path], qualified, change['content'])
        lost = item['visible_run']
        stage = 'visible'
    else:
        raise ValueError('Not an interrupted evaluation')
    if lost['run']['exit_code'] != 125:
        raise ValueError('Do not rerun a completed evaluation as a lost stage')
    tests = dict(case['original_tests'])
    for test in old['rounds'][0]['generation']['files']:
        tests[test['path']] = test['content']
    repo = Repository(name, old['input_revision'], tuple(source), tuple(tests), (case['target'][1],))
    folder = ARTIFACTS / f'recheck-{stage}-{slot(name)}'
    folder.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='d4-recheck-') as tmp:
        root = Path(tmp).resolve()
        write_files(root, source)
        write_files(root, tests)
        _write_support(root, case['support'])
        result = run_tests(root, repo, image_id=IMAGE, artifact_root=folder, support_files=tuple(case['support']))
    run = result.run
    print(name, stage, run.exit_code, run.passed, run.failed, run.errors, run.skipped, flush=True)
    if not result.cleanup_ok or run.snapshot_digest != lost['run']['snapshot_digest']:
        raise ValueError('Diagnostic did not recreate the same files')
    return run.successful


def weekday_matrix(task):
    """Cross-check the reordered weekday predicate independently of model evaluation."""
    case = task['case']
    previous = saved_report(ARTIFACTS, case['id'], 2)
    if previous['status'] != 'verified':
        raise ValueError('Expected verified weekday patch')
    item, = previous['repair']['attempts']
    change, = item['model_candidate']['replacements']
    path, name = case['target']
    sources = dict(case['sources'])
    sources[path] = replace_function(sources[path], name, change['content'])
    if sources != dict(previous['repair']['final_sources']):
        raise ValueError('Unbound weekday change')
    code = (PROJECT_ROOT / 'validation/p08d4/auxiliary/ordinal_matrix.py').read_text(encoding='utf-8')
    return {case['id']: dict(case=dict(case, sources=sources),
                             validation=dict(task['validation'], holdout_tests={EXTRA: code}))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--controls', action='store_true')
    action.add_argument('--weekday-matrix', action='store_true', help='Extra equivalence check on the weekday patch.')
    action.add_argument('--repeat-stage', action='store_true', help='Recheck a lost stage, no model calls.')
    action.add_argument('--rejected-control', action='store_true',
                        help='Run the extra date comparison checks on the old rejected patch.')
    action.add_argument('--call', action='store_true', help='Real model requests. Never retries.')
    action.add_argument('--replay', action='store_true', help='Rerun local verified proposals offline.')
    action.add_argument('--saved', action='store_true', help='Offline replay from the shared portable receipt.')
    parser.add_argument('--recover', action='store_true', help='New directory after an interrupted offline replay.')
    parser.add_argument('--attempt', type=int, default=1, choices=(1, 2, 3))
    parser.add_argument('--workers', type=int, default=1, choices=(1, 2, 3),
                        help='Concurrent isolated test sessions. Model calls remain serialized.')
    parser.add_argument('--tasks', nargs='+', choices=IDS)
    args = parser.parse_args()
    if args.recover and (not args.replay or not args.tasks or len(args.tasks) != 1):
        parser.error('--recover requires --replay and one interrupted task')
    tasks = load_inputs()
    controls = ARTIFACTS / 'controls-01'
    if args.controls:
        run_controls(controls, tasks, workers=args.workers)
        return 0
    if args.weekday_matrix:
        run_controls(ARTIFACTS / 'weekdays', weekday_matrix(tasks[IDS[0]]),
                     versions=('reference', 'repaired'), workers=1)
        return 0
    if args.rejected_control:
        run_controls(ARTIFACTS / 'old-patch', {IDS[0]: tasks[IDS[0]]}, versions=('rejected',))
        return 0
    if not args.saved:
        validate_controls(controls, tasks)
    names = args.tasks or IDS
    if len(set(names)) != len(names) or (args.attempt > 1 and not args.tasks):
        parser.error('Use a unique, explicit task list for supplements')
    if args.repeat_stage:
        if len(names) != 1:
            parser.error('Select one interrupted task')
        return 0 if repeat_interrupted_stage(tasks[names[0]], args.attempt) else 1
    clients, previous, replay_folders = {}, {}, {}
    attempt_numbers = dict.fromkeys(names, args.attempt)
    if args.call:
        folder = ARTIFACTS / f'attempt-{args.attempt}'
        for name in names:
            check_attempt(ARTIFACTS, name, args.attempt)
        config = checked_config(Config.from_env(PROJECT_ROOT / '.env'))
        budget = Budget(PROJECT_ROOT / 'artifacts/model-budget.json', max_attempts=None)
        if MODEL not in ModelClient(config, budget).list_models():
            raise ValueError('Approved model unavailable')
        for name in names:
            clients[name] = RecordedClient(config, budget, folder / slot(name))
    elif args.saved:
        from scripts.audit_p08d4 import load_receipt
        receipt = load_receipt()
        folder = ARTIFACTS / ('portable-' + uuid.uuid4().hex[:12])
        print('Offline receipt replay', folder.name, flush=True)
        for name in names:
            item = receipt['cases'][name]['attempts'][-1]
            attempt_numbers[name] = item['number']
            previous[name] = item['stages']['repair_independent_validation']['snapshot_digest']
            clients[name] = SavedClient([item['generation'], item['repair']])
    else:
        for name in names:
            replay_folders[name] = next_replay(ARTIFACTS, name, args.attempt, args.recover)
            old = saved_report(ARTIFACTS, name, args.attempt)
            if old['status'] != 'verified':
                raise ValueError('Replay needs a verified original and a new directory')
            previous[name] = old['repair']['independent_validation']['run']['snapshot_digest']
            clients[name] = SavedClient([old['rounds'][0]['model_candidate'],
                                         old['repair']['attempts'][0]['model_candidate']])

    def run(name):
        output = replay_folders[name] if args.replay else folder
        result = execute(tasks[name], clients[name], output, attempt_numbers[name])
        success = result['status'] == 'verified'
        if not args.call and success:
            if (clients[name].candidates or previous[name] !=
                    result['repair']['independent_validation']['run']['snapshot_digest']):
                raise ValueError('Replay changed the evaluated files')
        print(slot(name), name, result['status'], result['elapsed_seconds'], flush=True)
        return success

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        outcomes = list(pool.map(run, names))
    return 0 if all(outcomes) else 1


if __name__ == '__main__':
    raise SystemExit(main())
