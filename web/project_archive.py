"""Read-only view of the 30 local HTTP acceptance downloads. No database import."""
from execution.proposals import checked_path
from repair.fixtures import PROJECT_ROOT
from web.project_receipt import load_receipt, observation_notes
from web.projects import catalog


class ProjectArchive:
    def __init__(self, jobs, rechecks=()):
        expected = {task['id'] for project in catalog() for task in project['tasks']}
        self.index = {j['case_id']: {'id': j['id'], 'status': j['status']} for j in jobs}
        self.by_id = {j['id']: j for j in jobs}
        if (set(self.index) != expected or len(jobs) != len(expected) or len(self.by_id) != len(expected)
                or any(j['mode'] != 'project' or j['status'] not in ('succeeded', 'failed')
                       or j['result']['evidence'] != 'real-project' for j in jobs)):
            raise ValueError('unexpected project history')
        self.rows = [{k: j[k] for k in ('id', 'case_id', 'mode', 'status', 'cancel', 'created', 'updated')}
                     for j in sorted(jobs, key=lambda j: (j['created'], j['id']), reverse=True)]
        for entry in rechecks:
            extra = entry['job']
            first = self.index[extra['case_id']]
            if (first['id'] != entry['original'] or first['status'] != 'failed' or 'recheck' in first
                    or extra['id'] in self.by_id or extra['mode'] != 'project'
                    or extra['status'] not in ('succeeded', 'failed') or extra['result']['evidence'] != 'real-project'):
                raise ValueError('unexpected recheck identity')
            first['recheck'] = extra['id']
            self.by_id[extra['id']] = extra

    def summaries(self, limit, offset):
        if not 1 <= limit <= 100 or not 0 <= offset < 2**63:
            raise ValueError('invalid pagination')
        return dict(total=len(self.rows), limit=limit, offset=offset, tasks=self.rows[offset:offset + limit])


def load_archive(root=PROJECT_ROOT):
    path = checked_path(root, 'evidence/p08d6-web-runs.json')
    if not path.is_file():
        return None
    data = load_receipt(path)
    archive = ProjectArchive([row['job'] for row in data['records']], data['rechecks'])
    try:
        notes = observation_notes(data, root)
    except (ValueError, OSError):
        # Optional notes cannot disable the independently checked original records.
        return archive
    for key, note in notes.items():
        archive.index[key]['observation'] = note
    return archive
