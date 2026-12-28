"""Single, opt-in runs against fixed, reviewed project snapshots. No URL fetching."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess

from execution.proposals import checked_path
from experiments.formal_tasks_v2 import load_formal_tasks
from experiments.runner import WEB_SCOPE, run_experiment
from experiments.runtime_v2 import IMAGE
from models.adapter import Budget, Config, ModelClient
from repair.fixtures import PROJECT_ROOT
from repository.project_info import read_project_info
from web.explanations import TASK_GUIDES

VERSION = 'p08d6-v1'
_FREEZE = 'c748ec9fd3a7fb785a405275eb4a4ec376a6509ae26aa7d47834d001942f3db9'
_PROJECTS = 'experiments/projects.json'
_PUBLIC = 'experiments/p08b-v2-tasks.json'
_PRIVATE = 'validation/p08b-v2-evaluation.json'


class ImageUnavailable(ValueError):
    """The reviewed local Docker image could not be used."""


def verify_image(image):
    try:
        result = subprocess.run(['docker', 'image', 'inspect', image, '--format', '{{.Id}}'],
                                capture_output=True, text=True, check=True, timeout=20)
        if not result.returncode and result.stdout.strip() == image:
            return
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    raise ImageUnavailable('无法核验本机执行镜像。请启动 Docker 并检查固定镜像 ' + image)


def interrupted(job):
    """A missing result is distinct from a test suite that actually ran and failed."""
    return job['status'] == 'failed' and any(
        (s.get('exit_code'), s.get('failure_kind')) in ((125, 'environment'), (124, 'timeout'))
        and all(s.get(n) == 0 for n in ('passed', 'failed', 'errors', 'skipped'))
        for s in job['result'].get('stages', ()))


def _checked(root, path, expected):
    data = checked_path(root, path).read_bytes().replace(b'\r\n', b'\n')
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('project manifest failed verification')
    return json.loads(data)


def catalog(root=PROJECT_ROOT):
    """Read only the three pinned input files. Never serialize validation material."""
    manifest = _checked(root, 'evidence/p08b-v2-freeze.json', _FREEZE)
    hashes = {entry['path']: entry['sha256'] for entry in manifest['files']}
    items = _checked(root, _PROJECTS, hashes[_PROJECTS])['projects']
    public = _checked(root, _PUBLIC, hashes[_PUBLIC])['tasks']
    private = _checked(root, _PRIVATE, hashes[_PRIVATE])['tasks']
    result = []
    for item in items:
        tasks = []
        for entry in public:
            if entry['project_id'] != item['id']:
                continue
            key = entry['id']
            title, explanation, example = TASK_GUIDES[key]
            tasks.append(dict(id=key, **entry['target'], defect_type=private[key]['defect_type'],
                              title=title, explanation=explanation, example=example))
        tasks.sort(key=lambda t: (t['path'], t['line']))
        result.append(dict(id=item['id'], url=item['url'], tag=item['tag'], commit=item['commit'], tasks=tasks))
    return result


def load_inputs(root=PROJECT_ROOT):
    """Verify Git origin, tag, clean tree, source/test inventories, wheels and oracle.
    Keep these exact bytes in memory for the lifetime of this service.
    """
    approved = catalog(root)
    repos = root / 'reference/p08'
    rows = load_formal_tasks(root/_PUBLIC, root/_PRIVATE, catalog_path=root/_PROJECTS,
                             reference_root=repos, resource_root=root/'artifacts/p08a/image/wheels')
    lookup = {t['id']: (p, t) for p in approved for t in p['tasks']}
    if len(rows) != len(lookup) or {row['case']['id'] for row in rows} != set(lookup):
        raise ValueError('incomplete project task set')
    notes = {p['id']: read_project_info(repos / p['id']) for p in approved}
    inputs = {}
    for row in rows:
        key = row['case']['id']
        project, task = lookup[key]
        if (row['provenance']['task']['project_id'] != project['id']
                or row['case']['target'] != (task['path'], task['qualified_name'])
                or row['evaluation']['defect_type'] != task['defect_type'] or not notes[project['id']]):
            raise ValueError('project and reviewed target differ')
        inputs[key] = (row, notes[project['id']])
    return inputs


def _stage(label, execution):
    run = execution['run']
    return dict(label=label, cleanup_ok=execution['cleanup_ok'],
                failure_kind=(run.get('failure') or {}).get('kind'),
                **{k: run[k] for k in ('run_id', 'exit_code', 'passed', 'failed', 'errors', 'skipped')})


def public_run(report, project, task):
    """Project an in-process result onto the public schema. Never expose raw logs."""
    if (report['case_id'] != task['id'] or report['scope'] != WEB_SCOPE
            or report['image_id'] != IMAGE or report['group'] != 'B1'):
        raise ValueError('unexpected runner result')
    stages = [_stage(e['label'], e['result']) for e in report['executions']]
    generation = next(iter(report['rounds']), {})
    proposed = generation.get('generation') or {}
    repair = report.get('repair') or {}
    attempt = next(iter(repair.get('attempts', ())), {})
    for label, execution in (
            ('repair-baseline', repair.get('baseline')), ('initial', repair.get('initial_failure')),
            ('reproduction', repair.get('reproduction')), ('visible', attempt.get('visible_run')),
            ('regression', attempt.get('original_regression_run')), ('after-rollback', attempt.get('refreshed_failure')),
            ('independent', repair.get('independent_validation'))):
        if execution:
            stages.append(_stage(label, execution))
    verified = report['status'] == 'verified'
    if verified:
        final = stages[-1] if stages else {}
        # Only the live runner can establish reviewed upstream platform skips.
        if (repair.get('status') != 'verified' or final.get('label') != 'independent'
                or not final['cleanup_ok'] or not final['passed'] or final['errors'] or final['failed']
                or final['exit_code'] or final['failure_kind']):
            raise ValueError('missing independent verification')
    calls = []
    for role, item in (('generate', generation), ('repair', attempt)):
        result = item.get('completion')
        if result:
            usage = {k: v for k, v in (result.get('usage') or {}).items()
                     if k in ('prompt_tokens', 'completion_tokens', 'total_tokens') and type(v) is int}
            calls.append(dict(role=role, model=result['model'], usage=usage))
    coverage = {label: {k: {field: value[k][field] for field in ('covered', 'total')}
                        for k in ('lines', 'branches')}
                for label, value in report['coverage'].items()
                if label in ('baseline', 'round-1', 'repaired-visible')}
    return dict(schema=VERSION, evidence='real-project', origin='injected', scope=WEB_SCOPE,
                project={k: project[k] for k in ('id', 'tag', 'url', 'commit')}, task=task,
                run_id=report['run_id'], input_revision=report.get('input_revision'), image_id=IMAGE,
                status=report['status'], semantic='pending' if verified else 'not_verified',
                elapsed_seconds=report['elapsed_seconds'], stages=stages, coverage=coverage, calls=calls,
                tests=[dict(path=f['path'], content=f['content']) for f in proposed.get('files', ())],
                rationale=proposed.get('rationale') or '', patch_diff=attempt.get('patch_diff') or '',
                diagnosis=(attempt.get('proposal') or {}).get('diagnosis') or '')


def project_runner(artifact_root: Path, *, model=None):
    verify_image(IMAGE)
    inputs = load_inputs()
    lookup = {t['id']: (p, t) for p in catalog() for t in p['tasks']}

    def run(job, cancelled, *, progress=None):
        stopped = dict(status='cancelled', evidence='real-project')
        if cancelled():
            return stopped
        key = job['case_id']
        if key not in inputs or key not in lookup:
            raise ValueError('unknown project task')
        row, info = inputs[key]
        config = Config.from_env(PROJECT_ROOT / '.env')
        if model:
            config = replace(config, model=model)
        client = ModelClient(config, Budget(PROJECT_ROOT / 'artifacts/model-budget.json', max_attempts=None),
                             thinking_mode='disabled')
        if config.model not in client.list_models():
            raise ValueError('model not authorized')
        if cancelled():
            return stopped
        report = run_experiment(row['case'], row['validation'], group='B1', client=client, image_id=IMAGE,
                                artifact_root=artifact_root, cancelled=cancelled, run_id=job['id'],
                                scope=WEB_SCOPE, project_info=info, progress=progress)
        if report['run_id'] != job['id']:
            raise ValueError('project run identity mismatch')
        output = public_run(report, *lookup[key])
        client.ensure_safe(output)
        return output
    return run
