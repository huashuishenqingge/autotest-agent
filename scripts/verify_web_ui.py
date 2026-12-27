"""Run the optional Chrome checks against temporary evidence and demo databases only."""
from contextlib import contextmanager
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread

from web.server import Application, LocalHTTPServer, Store, handler, import_saved_evidence


@contextmanager
def local_app(root, mode):
    app = Application(Store(root / (mode + '.sqlite3')), mode=mode)
    if mode == 'evidence':
        import_saved_evidence(app.store)
    elif mode == 'demo':
        app.start()
    else:
        raise ValueError(mode)
    with LocalHTTPServer(('127.0.0.1', 0), handler(app)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()
            app.close()


if __name__ == '__main__':
    with TemporaryDirectory() as directory:
        root = Path(directory)
        with local_app(root, 'evidence') as evidence, local_app(root, 'demo') as demo:
            run(['node', str(Path(__file__).with_suffix('.cjs')), evidence, demo], check=True)
