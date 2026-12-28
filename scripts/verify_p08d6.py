"""Opt-in acceptance client for P08D-6. One approved target per HTTP request.

No CLI option can change Git, source, model provider, image or service destination.
The default operation validates inputs offline. A separate explicit action can
recheck missing container results. No operation modifies the V2 campaign.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import json
import subprocess
from threading import Thread
import time
from urllib.request import build_opener, ProxyHandler, Request
import uuid

from models.adapter import Config
from repair.fixtures import PROJECT_ROOT
from web import preview, projects
from web.project_receipt import MODEL, interrupted
from web.server import Application, LocalHTTPServer, Store, data_lease, handler, real_runner

DATA = PROJECT_ROOT / 'artifacts/p08d6/real'
RECHECKS = DATA.parent / 'rechecks'
P06_IMAGE = 'sha256:fa0bf12db21a77915cb1c9c9b250978ce25ef6c27520086d14ef68a748dc89a4'
ROUTE = '/api/projects/runs'


def snapshot_zip(project):
    name = project['id']
    root = PROJECT_ROOT / 'reference' / 'p08' / name
    stem = name + '-' + project['tag']
    raw = subprocess.run(['git', '-C', str(root), 'archive', '--format=zip',
                          '--prefix='+stem+'/', project['commit']], capture_output=True,
                         check=True, timeout=30).stdout
    return stem, raw


def preview_projects():
    """Archive committed files only, in memory. The web worker sees the ZIP, not its origin."""
    counts = {}
    for project in projects.catalog():
        name = project['id']
        stem, raw = snapshot_zip(project)
        prefix = stem + '/'
        index = preview.preview_zip(raw)
        modules = index['modules']
        targets = {(module['path'], fn['name']) for module in modules for fn in module['functions']}
        expected = {(prefix + t['path'], t['qualified_name']) for t in project['tasks']}
        if index['issues'] or not expected <= targets:
            raise ValueError(name + ' static preview incomplete')
        counts[name] = dict(modules=len(modules), sources=sum(m['kind']=='source' for m in modules),
                            tests=sum(m['kind']=='test' for m in modules),
                            functions=sum(len(m['functions']) for m in modules), targets=len(expected))
    return counts


@contextmanager
def local_service(data):
    config = Config.from_env(PROJECT_ROOT / '.env')
    if config.base_url != 'https://api.llm.ustc.edu.cn/v1':
        raise ValueError('This live check uses the authorized USTC service only.')
    projects.verify_image(P06_IMAGE)
    with data_lease(data):
        runner = projects.project_runner(data / 'project-runs', model=MODEL)
        app = Application(Store(data / 'tasks.sqlite3'), mode='real', project_runner=runner,
                          runner=real_runner(P06_IMAGE, data / 'runs', model=MODEL))
        with LocalHTTPServer(('127.0.0.1', 0), handler(app)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            app.start()
            try:
                yield f'http://127.0.0.1:{server.server_port}'
            finally:
                server.shutdown()
                thread.join()
                app.close()


def run_live(only, *, recheck=False):
    data = RECHECKS if recheck else DATA
    with local_service(data) as url:
        opener = build_opener(ProxyHandler({}))
        headers = {'Content-Type': 'application/json', 'Origin': url}

        def request(path, body=None):
            payload = json.dumps(body).encode() if body is not None else None
            with opener.open(Request(url + path, data=payload, headers=headers), timeout=20) as response:
                if path.endswith('/download') and 'attachment' not in response.headers.get('Content-Disposition', ''):
                    raise ValueError('Missing download')
                return json.load(response)

        headers['X-Task-Token'] = request('/api/info')['token']
        page = request('/api/projects')
        if page != {'schema': projects.VERSION, 'projects': projects.catalog(), 'enabled': True}:
            raise ValueError('Unexpected catalog or mode')
        selected = [(p['id'], t['id']) for p in page['projects'] for t in p['tasks'] if only in (None, t['id'])]
        if recheck:
            selected = [(p, t) for p, t in selected if interrupted(
                json.loads((DATA / 'downloads' / (t + '.json')).read_bytes()))]
            if not selected:
                print('No missing container results.')
                return
        if not selected:
            raise ValueError('Unknown task')
        counts = Counter()
        for i, (project, task) in enumerate(selected, 1):
            print(f'{i:02}/{len(selected)}  {task}', flush=True)
            prefix = 'p08d6-container-recheck/' if recheck else 'p08d6-verification/'
            identity = uuid.uuid5(uuid.NAMESPACE_URL, prefix + task).hex
            body = dict(request_id=identity, project_id=project, task_id=task)
            job = request(ROUTE, body)
            if job['mode'] != 'project' or job['case_id'] != task or job['id'] != request(ROUTE, body)['id']:
                raise ValueError('Unexpected task identity')
            endpoint = ROUTE + '/' + job['id']
            deadline = time.monotonic() + 1800
            while job['status'] in ('queued', 'running'):
                if time.monotonic() > deadline:
                    request(endpoint + '/cancel', {})
                    raise TimeoutError('No result within 30 minutes, cancellation requested.')
                time.sleep(1)
                job = request(endpoint)
            saved = request(endpoint + '/download')
            if saved != job or saved['result'].get('run_id') != job['id']:
                raise ValueError('Run did not produce a matching downloadable report. Inspect local artifacts.')
            folder = data / 'downloads'
            folder.mkdir(exist_ok=True)
            path = folder / (task + '.json')
            if path.exists():
                if json.loads(path.read_bytes()) != saved:
                    raise ValueError('Changed previously saved result')
            else:
                with path.open('x', encoding='utf-8') as file:
                    json.dump(saved, file, ensure_ascii=False, indent=2)
            result = job['result']
            counts[result['status']] += 1
            print(f"  {job['status']} / {result['status']}, {len(result['calls'])} replies, "
                  f"{result['elapsed_seconds']}s", flush=True)
        if request('/api/tasks')['total'] or request(ROUTE+'?limit=100')['total'] < len(selected):
            raise ValueError('Project history count or mode isolation mismatch')
        print(dict(counts))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument('--run', metavar='TASK_ID', help='live single target (paid, explicit opt-in)')
    choice.add_argument('--run-all', action='store_true', help='all 30 one by one; reuse existing receipts (paid)')
    choice.add_argument('--recheck-interruptions', action='store_true',
                        help='separate one-time recheck of missing container results only (paid)')
    args = parser.parse_args()
    if args.run_all or args.run is not None or args.recheck_interruptions:
        run_live(args.run, recheck=args.recheck_interruptions)
    else:
        print('Reviewed projects:', dict(Counter(row['provenance']['task']['project_id']
                                                for row, _ in projects.load_inputs().values())))
        print('ZIP previews:', json.dumps(preview_projects(), sort_keys=True))
