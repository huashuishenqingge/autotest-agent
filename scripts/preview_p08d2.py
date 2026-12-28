"""Offline context audit on the frozen 30 inputs. No model, execution or result writes."""
import hashlib
import json

from experiments.context import SCOPED_GENERATION_SYSTEM, build_messages
from experiments.formal_tasks_v2 import load_formal_tasks
from repair.fixtures import PROJECT_ROOT
from repository.project_info import read_project_info
from workflow.state import GenerateInput, Policy, Repository


def preview(root=PROJECT_ROOT):
    projects = root / 'reference/p08'
    tasks = load_formal_tasks(root / 'experiments/p08b-v2-tasks.json',
                              root / 'validation/p08b-v2-evaluation.json',
                              catalog_path=root / 'experiments/projects.json',
                              reference_root=projects, resource_root=root / 'artifacts/p08a/image/wheels')
    summaries, groups = {}, {}
    for task in tasks:
        case = task['case']
        project = task['provenance']['task']['project_id']
        if project not in summaries:
            summaries[project] = read_project_info(projects / project)
        sources, tests = case['sources'], case['original_tests']
        repo = Repository(case['id'], 'read-only-preview', tuple(sources), tuple(tests), (case['target'][1],))
        request = GenerateInput('preview', repo, Policy(), tuple(case['requirements']), tuple(sources.items()))
        messages, audit = build_messages(request, request.requirements, case['target'], tuple(tests.items()),
                                         SCOPED_GENERATION_SYSTEM, project_info=summaries[project])
        info = audit['project_info']
        actual = json.loads(messages[1]['content']).get('project_context', [])
        hashes = [(item['path'], hashlib.sha256(item['content'].encode()).hexdigest()) for item in actual]
        expected = [(item['path'], item['sha256']) for item in info['selected']]
        if hashes != expected or {item['kind'] for item in actual} != {'readme', 'config'}:
            raise ValueError(f"{case['id']}: missing or inconsistent project notes")
        size = sum(len(message['content']) for message in messages)
        if size != audit['characters'] or size > 16000:
            raise ValueError(f"{case['id']}: inconsistent prompt length")
        selection = {'selected': [path for path, _ in hashes],
                     'omitted': [[item['path'], item['reason']] for item in info['omitted']]}
        group = groups.setdefault(project, dict(selection, count=0, characters=[size, size]))
        if any(group[key] != value for key, value in selection.items()):
            raise ValueError(f"{case['id']}: review variation in selected project notes")
        group['count'] += 1
        low, high = group['characters']
        group['characters'] = [min(low, size), max(high, size)]
    if len(groups) != 5 or any(group['count'] != 6 for group in groups.values()):
        raise ValueError('Expected six tasks for each of the five projects')
    return groups


if __name__ == '__main__':
    result = preview()
    print(json.dumps(result, indent=2, sort_keys=True))
    evidence = json.loads((PROJECT_ROOT / 'evidence/p08d2-repository-context.json').read_bytes())
    if result != evidence['offline_previews']:
        raise SystemExit('Local preview differs from the recorded project selection or length range.')
