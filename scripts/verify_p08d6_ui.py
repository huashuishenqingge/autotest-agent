"""Exercise the projects page against a temporary local service. No live submissions."""
import argparse
from contextlib import contextmanager
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread
import time

from scripts.verify_web_ui import local_app
from web.project_archive import load_archive
from web.projects import catalog
from web.server import Application, LocalHTTPServer, Store, handler


@contextmanager
def serve(app):
    with LocalHTTPServer(('127.0.0.1', 0), handler(app)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        if app.mode == 'real':
            app.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()
            app.close()


def simulated_runs(root):
    """Real local queue, downloads and cancellation. Neither runner is a live model."""
    p = catalog()[0]
    first, second = p['tasks'][:2]
    store = Store(root/'ui.sqlite3')

    def simulate(job, cancelled, *, progress=None):
        if job['case_id'] == first['id']:
            if progress:
                progress('generate')
            while not cancelled():
                time.sleep(.02)
            return dict(status='cancelled', evidence='simulated')
        if job['case_id'] != second['id']:
            raise ValueError('unexpected target in UI check')
        return dict(status='verified', semantic='pending', task=second, project=p,
                    origin='injected', evidence='simulated', elapsed_seconds=4,
                    stages=[dict(label='independent', passed=7, failed=0, errors=0, skipped=0,
                                 cleanup_ok=True, exit_code=0)],
                    coverage=dict(baseline=dict(lines=dict(covered=1, total=2), branches=dict(covered=0, total=0))),
                    calls=[dict(role='generate', model='mock', usage=dict(total_tokens=15))],
                    tests=[dict(path='tests/generated/test.py', content='assert "<img src=x onerror=alert(1)>"')],
                    rationale='Input <script>bad()</script>', diagnosis='fixture',
                    patch_diff='--- a/file.py\n+++ b/file.py\n@@\n-old\n+new\n')

    for i in range(7):
        job = store.create(first['id'], 'project')
        if i == 0:
            stage = dict(label='after-rollback', passed=0, failed=0, errors=0, skipped=0,
                         cleanup_ok=True, failure_kind='environment', exit_code=125)
            store.finish(job['id'], dict(status='repair_restored_state_not_repairable',
                                         evidence='simulated', stages=[stage]))
        else:
            store.finish(job['id'], dict(status='not_detected', evidence='simulated'))
    return Application(store, mode='real', runner=simulate, project_runner=simulate)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-zips', action='store_true',
                        help='also preview the five locally available pinned Git archives')
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        extra = []
        if args.project_zips:
            from scripts.verify_p08d6 import snapshot_zip
            for project in catalog():
                stem, data = snapshot_zip(project)
                (root/(stem+'.zip')).write_bytes(data)
            extra.append(str(root))
        evidence = Application(Store(root/'archived.sqlite3'), mode='evidence', archive=load_archive())
        with local_app(root, 'demo') as base, serve(simulated_runs(root)) as simulated, serve(evidence) as archive:
            run(['node', str(Path(__file__).with_suffix('.cjs')), base, simulated, archive, *extra], check=True)
