"""Local P07 task service. Run: python -m web.server --port 8765."""
import argparse
import errno
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import urlsplit, parse_qs
import uuid

from repair.fixtures import PROJECT_ROOT
from web import preview, projects
from web.cases import (CATALOG_VERSION, demo_example, public_catalog, public_result,
                       reviewed_tasks, workflow_inputs)

STATIC = Path(__file__).parent / 'static'
STATIC_ROUTES = {
    '/': ('index.html', 'text/html'),
    '/projects': ('projects.html', 'text/html'),
    '/projects.js': ('projects.js', 'text/javascript'),
    '/project-runs.js': ('project-runs.js', 'text/javascript'),
    '/projects.css': ('projects.css', 'text/css'),
    '/experiments': ('experiments.html', 'text/html'),
    '/app.js': ('app.js', 'text/javascript'),
    '/experiments.js': ('experiments.js', 'text/javascript'),
    '/ui.js': ('ui.js', 'text/javascript'),
    '/style.css': ('style.css', 'text/css'),
    '/icons.svg': ('icons.svg', 'image/svg+xml'),
    '/brand.svg': ('brand.svg', 'image/svg+xml'),
}
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError('unsupported task database schema')
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, case_id TEXT, mode TEXT, status TEXT, cancel INTEGER, created REAL, updated REAL, result TEXT)')
            db.execute("UPDATE tasks SET status='interrupted',updated=? WHERE status IN ('queued','running')", (time.time(),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, case_id, mode, *, task_id=None):
        task_id = task_id or uuid.uuid4().hex
        now = time.time()
        with self.connect() as db:
            db.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)',
                       (task_id, case_id, mode, 'queued', 0, now, now, '{}'))
        return self.get(task_id)

    def get(self, task_id):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        data = dict(row)
        data['result'] = json.loads(data['result'])
        return data

    def list(self):
        with self.connect() as db:
            ids = [r[0] for r in db.execute('SELECT id FROM tasks ORDER BY created DESC LIMIT 100')]
        return [self.get(i) for i in ids]

    def summaries(self, limit=25, offset=0, *, mode=None):
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or not 0 <= offset < 2**63:
            raise ValueError('invalid pagination')
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            # Inspect only failed project rows, one at a time. Summaries never
            # expose result bodies, tests or patches.
            rows = db.execute("SELECT id,case_id,mode,status,cancel,created,updated, "
                              "CASE WHEN mode='project' AND status='failed' THEN result END AS failed_result "
                              "FROM tasks WHERE (? IS NULL OR mode=?) ORDER BY created DESC,id DESC LIMIT ? OFFSET ?",
                              (mode, mode, limit, offset))
            tasks = []
            for row in rows:
                task = dict(row)
                failed = task.pop('failed_result')
                if failed and projects.interrupted(dict(task, result=json.loads(failed))):
                    task['execution_interrupted'] = True
                tasks.append(task)
            total = db.execute('SELECT COUNT(*) FROM tasks WHERE (? IS NULL OR mode=?)',
                               (mode, mode)).fetchone()[0]
        return {'tasks': tasks, 'total': total, 'limit': limit, 'offset': offset}

    def active_count(self):
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0]

    def interrupt_queued(self):
        with self.connect() as db:
            db.execute("UPDATE tasks SET status='interrupted',updated=? WHERE status='queued'", (time.time(),))

    def cancel(self, task_id):
        self.get(task_id)
        with self.connect() as db:
            db.execute("UPDATE tasks SET cancel=1, status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,updated=? WHERE id=? AND status NOT IN ('succeeded','failed','cancelled','interrupted')", (time.time(), task_id))
        return self.get(task_id)

    def claim(self, *, mode=None, include_projects=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT id FROM tasks WHERE status='queued' AND (? IS NULL OR mode IN (?,?)) "
                             "ORDER BY created, id LIMIT 1", (mode, mode, 'project' if include_projects else None)).fetchone()
            if row:
                db.execute("UPDATE tasks SET status='running',updated=? WHERE id=?", (time.time(), row[0]))
        return self.get(row[0]) if row else None

    def project_stage(self, task_id, label):
        with self.connect() as db:
            db.execute("UPDATE tasks SET result=?,updated=? WHERE id=? AND mode='project' "
                       "AND status='running' AND cancel=0",
                       (json.dumps({'stage': label}), time.time(), task_id))

    def finish(self, task_id, result, *, interrupted=False):
        # Serializing a real result can take long enough for cancellation to
        # arrive. Read the flag after serialization, inside the write transaction.
        payload = json.dumps(result, ensure_ascii=False)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,cancel FROM tasks WHERE id=?', (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            if row[0] in TERMINAL:
                return
            if row[1]:
                status = 'cancelled'
                if result.get('status') != 'cancelled':
                    # Preserve the underlying workflow, even when it finished
                    # successfully just before the cancellation was accepted.
                    payload = json.dumps(dict(result, status='cancelled'), ensure_ascii=False)
            elif result.get('status') == 'verified':
                status = 'succeeded'
            else:
                status = 'interrupted' if interrupted else 'failed'
            db.execute('UPDATE tasks SET status=?,result=?,updated=? WHERE id=?',
                       (status, payload, time.time(), task_id))


def demo_runner(task, cancelled):
    for _ in range(8):
        if cancelled():
            return {'status': 'cancelled', 'evidence': 'simulated'}
        time.sleep(.1)
    return demo_example(task['case_id'])


def visible_logs(workflow, base):
    """Never traverse model JSON or expose tracebacks from oracle and holdout runs."""
    from execution.proposals import checked_path
    repair = workflow.get('repair') or {}
    stages = [workflow.get(k) for k in ('baseline', 'generated_only', 'full_before')]
    stages.extend(repair.get(k) for k in ('baseline', 'initial_failure', 'reproduction'))
    for attempt in repair.get('attempts', []):
        stages.extend(attempt.get(k) for k in ('visible_run', 'original_regression_run', 'refreshed_failure'))
    for stage in stages:
        location = (stage or {}).get('artifact_directory')
        if not isinstance(location, str):
            continue
        try:
            relative = Path(location).relative_to(base)
            if not relative.parts:
                continue
            file = checked_path(base, (relative / 'log.txt').as_posix())
            with file.open('rb') as stream:
                text = stream.read(65536).decode('utf-8', errors='replace')
            yield str(relative) + '\n' + text
        except (OSError, ValueError):
            yield '执行日志不可读取'


def real_runner(image_id, artifact_root, *, model=None, feedback=False):
    from models.adapter import Config, Budget, ModelClient
    from workflow.orchestrator import run_case, feedback_case
    inputs = workflow_inputs()

    def run(task, cancelled):
        if cancelled():
            return {'status': 'cancelled', 'evidence': 'real', 'coverage': {}}
        config = Config.from_env(PROJECT_ROOT / '.env', model=model)
        client = ModelClient(config,
                             Budget(PROJECT_ROOT / 'artifacts/model-budget.json', max_attempts=None),
                             thinking_mode='disabled')
        if client.config.model not in client.list_models():
            raise ValueError('model not authorized')
        source, validation = inputs[task['case_id']]
        case = dict(source, require_coverage=feedback or source.get('defect_type', 'boundary') != 'boundary')
        result = run_case(case, validation, client=client,
                          image_id=image_id, artifact_root=artifact_root, cancelled=cancelled)
        child = None
        status = result['status']
        logs = []
        if feedback and status == 'verified':
            if cancelled():
                status = 'cancelled'
                logs.append('父任务已验证。收到停止请求，未启动覆盖率反馈子任务。')
            else:
                child = run_case(feedback_case(case, result), validation, client=client,
                                 image_id=image_id, artifact_root=artifact_root, cancelled=cancelled)
                status = child['status']
        base = Path(artifact_root).resolve()
        logs.extend(visible_logs(result, base))
        if child:
            logs.extend(visible_logs(child, base))
        if result.get('reference'):
            logs.append('参考实现和独立验证仅展示结果，不公开评测日志。')
        output = {'evidence': 'real', 'workflow': result, 'status': status,
                  'coverage': result.get('coverage', {}), 'feedback_child': child, 'logs': logs}
        output = public_result(output)
        client.ensure_safe(output)
        return output
    return run


class ProjectError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Application:
    def __init__(self, store, *, mode='demo', runner=None, project_runner=None, archive=None):
        if project_runner is not None and mode != 'real':
            raise ValueError('project runs require real mode')
        if archive is not None and mode != 'evidence':
            raise ValueError('project acceptance history is read-only')
        self.archive = archive
        self.project_runner = project_runner
        self.store = store
        self.mode = mode
        self.runner = runner if runner is not None or mode != 'demo' else demo_runner
        self.token = secrets.token_urlsafe(32)
        self.case_catalog = public_catalog(history=mode == 'evidence')
        self.cases = [c['case_id'] for c in self.case_catalog]
        self.stop = threading.Event()
        self.thread = None
        self.submit_lock = threading.Lock()
        # Bound memory while receiving archives, before the parser starts.
        self.upload_slots = threading.BoundedSemaphore(2)

    def submit(self, body):
        if self.mode == 'evidence':
            raise ValueError('历史证据模式只读，请用演示或真实模式创建任务')
        if not isinstance(body, dict) or set(body) != {'case_id'} or body['case_id'] not in self.cases:
            raise ValueError('请选择已审核的任务，不接受路径、命令或密钥')
        with self.submit_lock:
            if self.stop.is_set():
                raise ValueError('service is shutting down')
            if self.store.active_count() >= 10:
                raise ValueError('任务队列已满')
            return self.store.create(body['case_id'], self.mode)

    def submit_project(self, body):
        if not self.project_runner:
            raise ProjectError(403, '当前服务未启用项目实跑。')
        if (not isinstance(body, dict) or set(body) != {'request_id', 'project_id', 'task_id'}
                or not all(isinstance(value, str) for value in body.values())
                or not re.fullmatch('[a-f0-9]{32}', body['request_id'])):
            raise ProjectError(400, '请提交一个已审核的目标和有效请求编号。')
        if not any(p['id'] == body['project_id'] and t['id'] == body['task_id']
                   for p in projects.catalog() for t in p['tasks']):
            raise ProjectError(400, '项目与任务不匹配，请重新选择。')
        # The service exclusively leases this database. A single lock protects
        # look-up, capacity and insert. The primary key survives restarts.
        identity = uuid.uuid5(uuid.NAMESPACE_URL, projects.VERSION + '/' + body['request_id']).hex
        with self.submit_lock:
            if self.stop.is_set():
                raise ProjectError(503, '服务正在关闭。')
            try:
                previous = self.store.get(identity)
            except KeyError:
                if self.store.active_count() >= 10:
                    raise ProjectError(429, '任务队列已满，请稍后再试。')
                return self.store.create(body['task_id'], 'project', task_id=identity)
            if previous['mode'] != 'project' or previous['case_id'] != body['task_id']:
                raise ProjectError(409, '同一请求编号已用于其他目标。')
            return previous

    def get(self, task_id, *, project=False):
        if project and self.archive:
            return self.archive.by_id[task_id]
        task = self.store.get(task_id)
        if ((project and not self.project_runner)
                or task['mode'] != ('project' if project else self.mode)):
            raise KeyError(task_id)
        return task

    def cancel(self, task_id, *, project=False):
        # An outstanding HTTP request must not mutate the database after the
        # worker has stopped or the data directory has changed hands.
        with self.submit_lock:
            if self.mode == 'evidence' or self.stop.is_set():
                raise ValueError('task cancellation unavailable')
            self.get(task_id, project=project)
            return self.store.cancel(task_id)

    def start(self):
        if self.mode == 'evidence' or not self.runner:
            raise ValueError('当前模式没有可用的任务执行器')
        self.thread = threading.Thread(target=self.work, daemon=False)
        self.thread.start()

    def work(self):
        while not self.stop.is_set():
            task = self.store.claim(mode=self.mode, include_projects=bool(self.project_runner))
            if task is None:
                self.stop.wait(.15)
                continue
            try:
                def cancelled():
                    return self.stop.is_set() or bool(self.store.get(task['id'])['cancel'])
                if task['mode'] == 'project':
                    result = self.project_runner(task, cancelled,
                                                 progress=lambda label: self.store.project_stage(task['id'], label))
                else:
                    result = self.runner(task, cancelled)
                # Output bound applies before database persistence and download.
                if len(json.dumps(result).encode()) > 4_000_000:
                    raise ValueError('result too large')
            except Exception:
                result = {'status': 'failed', 'evidence': 'real-project' if task['mode'] == 'project' else self.mode,
                          'error': '任务执行失败，请检查本机模型配置、镜像和执行产物。异常原文未公开。'}
            self.store.finish(task['id'], result, interrupted=self.stop.is_set())

    def close(self):
        with self.submit_lock:
            self.stop.set()
        if self.thread:
            while self.thread.is_alive():
                try:
                    self.thread.join(timeout=.2)
                except KeyboardInterrupt:
                    continue  # Keep the service lock until cleanup and persistence finish.
        self.store.interrupt_queued()


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, data, kind='application/json; charset=utf-8', download=False, filename='task-result.json'):
            payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            if download:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            try:
                self.end_headers()
                self.wfile.write(payload)
            except (ConnectionError, TimeoutError):
                # Closing a tab can race a poll or a persisted submission.
                # Never turn a failed delivery into a second, misleading 400.
                self.close_connection = True
                return
            if status >= 400 and getattr(self, 'unread_body', 0):
                self.discard_after_error()

        def discard_after_error(self):
            # The rejection is final. Deliver it before discarding any bytes.
            # Closing a socket with pending inbound data can reset it on Windows.
            self.close_connection = True
            remaining = min(self.unread_body, preview.MAX_UPLOAD + 1)
            deadline = time.monotonic() + .5
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                while remaining:
                    budget = deadline - time.monotonic()
                    if budget <= 0:
                        break
                    self.connection.settimeout(budget)
                    block = self.rfile.read1(min(65536, remaining))
                    if not block:
                        break
                    remaining -= len(block)
            except OSError:
                pass  # The client may have already closed its side.

        def boundary(self, write=False):
            expected = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get_all('Host', []) != [expected]:
                self.send(403, {'error': '仅允许本机地址'})
                return False
            origins = self.headers.get_all('Origin', [])
            if origins and origins != ['http://' + expected]:
                self.send(403, {'error': '拒绝跨站请求'})
                return False
            token = self.headers.get('X-Task-Token', '')
            if write and (len(self.headers.get_all('X-Task-Token', [])) != 1 or not token.isascii()
                          or len(token) > 256 or not secrets.compare_digest(token, app.token)):
                self.send(403, {'error': '无效的任务令牌'})
                return False
            return True

        def do_GET(self):
            if not self.boundary():
                return
            path = urlsplit(self.path).path
            if path in STATIC_ROUTES:
                name, mime = STATIC_ROUTES[path]
                try:
                    payload = (STATIC / name).read_bytes()
                except FileNotFoundError:
                    return self.send(404, {'error': '页面资源不存在'})
                return self.send(200, payload, mime + '; charset=utf-8')
            from web.experiments import serve
            if serve(self):
                return
            if path == '/api/info':
                return self.send(200, {'schema': 1, 'mode': app.mode, 'cases': app.cases,
                                       'case_catalog_version': CATALOG_VERSION, 'case_catalog': app.case_catalog,
                                       'token': app.token, 'can_submit': app.mode != 'evidence'})
            if path == '/api/projects/sample.zip':
                return self.send(200, preview.sample_zip(), 'application/zip', True, 'delivery-demo.zip')
            if path == '/api/projects':
                if urlsplit(self.path).query:
                    return self.send(400, {'error': '项目清单不接受额外参数'})
                try:
                    catalog = projects.catalog()
                except (KeyError, ValueError, OSError):
                    return self.send(503, {'error': '清单核验失败，请检查五项目的固定版本记录。'})
                page = {'schema': projects.VERSION, 'projects': catalog, 'enabled': bool(app.project_runner)}
                if app.archive:
                    page['archive'] = app.archive.index
                return self.send(200, page)
            project = path.startswith('/api/projects/runs')
            if project and not (app.project_runner or app.archive):
                return self.send(403, {'error': '当前服务未启用项目实跑。'})
            if path in ('/api/tasks', '/api/projects/runs'):
                try:
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=2)
                    if set(query) - {'limit', 'offset'} or any(len(v) != 1 for v in query.values()):
                        raise ValueError('invalid query')
                    limit, offset = int(query.get('limit', ['25'])[0]), int(query.get('offset', ['0'])[0])
                    if project and app.archive:
                        return self.send(200, app.archive.summaries(limit, offset))
                    return self.send(200, app.store.summaries(limit, offset, mode='project' if project else app.mode))
                except ValueError:
                    return self.send(400, {'error': '分页参数无效'})
            match = re.fullmatch(r'/api/(?:tasks|projects/runs)/([a-f0-9]{32})(/download)?', path)
            if match:
                if project and urlsplit(self.path).query:
                    return self.send(400, {'error': '记录不接受额外参数'})
                try:
                    return self.send(200, app.get(match[1], project=project), download=bool(match[2]),
                                     filename='project-' + match[1] + '.json' if project else 'task-result.json')
                except KeyError:
                    return self.send(404, {'error': '任务不存在'})
            self.send(404, {'error': '地址不存在'})

        def read_body(self, size):
            payload = bytearray()
            deadline = time.monotonic() + 5
            try:
                while len(payload) < size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return b''
                    self.connection.settimeout(remaining)
                    chunk = self.rfile.read1(min(65536, size - len(payload)))
                    if not chunk:
                        return b''
                    self.unread_body -= len(chunk)
                    payload += chunk
            except OSError:
                return b''
            return bytes(payload)

        def do_POST(self):
            url = urlsplit(getattr(self, 'path', ''))
            path = url.path
            is_preview = path == '/api/projects/preview'
            length = self.headers.get('Content-Length', '')
            size = int(length) if re.fullmatch('[0-9]{1,16}', length) else 0
            self.unread_body = size
            # Drain small JSON requests to avoid a Windows reset on rejection.
            # A ZIP can be much larger. Check access and capacity before reading it.
            payload = self.read_body(size) if not is_preview and 0 < size <= 4096 else b''
            if not self.boundary(True):
                return
            try:
                if path.startswith('/api/projects/'):
                    if self.headers.get('Origin') != f'http://127.0.0.1:{self.server.server_port}':
                        return self.send(403, {'error': '项目操作要求本机页面来源。'})
                    if url.query or url.fragment:
                        raise ValueError()
                if (not size or 'Transfer-Encoding' in self.headers
                        or len(self.headers.get_all('Content-Length', [])) != 1
                        or len(self.headers.get_all('Content-Type', [])) != 1):
                    raise ValueError()
                if is_preview:
                    if size > preview.MAX_UPLOAD:
                        return self.send(413, {'error': '请选择不超过 4 MiB 的 ZIP。'})
                    if self.headers.get('Content-Type') != 'application/zip':
                        return self.send(400, {'error': '请以 ZIP 格式上传本地归档。'})
                    if not app.upload_slots.acquire(blocking=False):
                        return self.send(429, {'error': '当前预览较多，请稍后再试。'})
                    try:
                        payload = self.read_body(size)
                        if len(payload) != size:
                            return self.send(400, {'error': 'ZIP 未完整接收，请重新选择文件。'})
                        result = preview.preview_zip(payload)
                    except ValueError as exc:
                        return self.send(400, {'error': str(exc)})
                    finally:
                        app.upload_slots.release()
                    return self.send(200, result)
                if self.headers.get('Content-Type') != 'application/json' or len(payload) != size:
                    raise ValueError()
                from models.adapter import strict_json
                body = strict_json(payload.decode('utf-8'))
                if path == '/api/tasks':
                    return self.send(202, app.submit(body))
                if path == '/api/projects/runs':
                    return self.send(202, app.submit_project(body))
                match = re.fullmatch(r'/api/(?:tasks|projects/runs)/([a-f0-9]{32})/cancel', path)
                if match and body == {}:
                    if path.startswith('/api/projects/') and not app.project_runner:
                        return self.send(403, {'error': '当前服务未启用项目实跑。'})
                    return self.send(200, app.cancel(match[1], project=path.startswith('/api/projects/')))
                self.send(404, {'error': '地址不存在'})
            except ProjectError as exc:
                self.send(exc.status, {'error': str(exc)})
            except KeyError:
                self.send(404, {'error': '任务不存在'})
            except (ValueError, TypeError, UnicodeError, RecursionError, OSError):
                self.send(400, {'error': '请求格式无效，请选择已审核任务'})
    return Handler



def import_saved_evidence(store):
    """Publish all nine cases and the P06 feedback child in one transaction."""
    tasks = list(reviewed_tasks())
    with store.connect() as db:
        for task_id, case_id, output in tasks:
            now = time.time()
            existing = db.execute('SELECT mode FROM tasks WHERE id=?', (task_id,)).fetchone()
            if existing and existing[0] != 'evidence':
                raise ValueError('saved evidence ID conflicts with an existing task')
            db.execute('INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?)',
                       (task_id, case_id, 'evidence', 'succeeded', 0, now, now, json.dumps(output)))


class LocalHTTPServer(ThreadingHTTPServer):
    # On Windows, HTTPServer's default SO_REUSEADDR allows *two* listeners
    # with overlapping addresses. Keep the normal fast restart on Unix.
    allow_reuse_address = os.name != 'nt'
    allow_reuse_port = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # The service only binds a numeric loopback address. HTTPServer's
        # reverse lookup can block before a competing process checks the lease.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _legacy_owner_exited(pid):
    """Check a PID-only marker left by the old, non-locking server."""
    if os.name == 'nt':
        # os.kill(pid, 0) would terminate a Windows process.
        import _winapi
        try:
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        except OSError as exc:
            return exc.winerror == 87  # ERROR_INVALID_PARAMETER: PID does not exist
        try:
            return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


@contextmanager
def data_lease(directory):
    """Hold a kernel lock until worker cleanup, including across startup.

    Keep one stable inode. Unlinking it on shutdown could give another server
    a different lock on the same directory. A crash releases the OS lock.
    """
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / 'server.lock'
    if marker.is_symlink():
        raise ValueError('服务锁文件不能是链接')
    with marker.open('a+b') as stream:
        if os.fstat(stream.fileno()).st_nlink != 1:
            raise ValueError('服务锁文件不能与其他文件共用')
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('数据目录已有服务或暂时无法加锁，请先关闭旧服务') from None
        try:
            tag = b'autotest-web-v2\n'
            previous = stream.read(64)
            if previous != tag:
                if previous and not (re.fullmatch(rb'[1-9][0-9]{0,9}', previous)
                                     and int(previous) <= 0x7fffffff
                                     and _legacy_owner_exited(int(previous))):
                    raise ValueError('旧版服务仍在运行或无法确认其状态，请先核实 server.lock')
                stream.truncate(0)
                stream.write(tag)
                stream.flush()
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port', type=int, default=8765)
    p.add_argument('--data', type=Path)
    p.add_argument('--open-browser', action='store_true',
                   help='open a read-only replay in the browser, using a temporary database by default')
    p.add_argument('--enable-real', action='store_true')
    p.add_argument('--enable-projects', action='store_true',
                   help='also allow single runs from five locally verified project snapshots')
    p.add_argument('--image-id')
    p.add_argument('--model', help='explicit authorized model override; does not change .env')
    p.add_argument('--feedback', action='store_true', help='run a coverage child after a verified parent')
    p.add_argument('--evidence', action='store_true', help='view nine saved cases and the P06 feedback child without executing')
    args = p.parse_args()
    if args.open_browser and not args.evidence:
        p.error('--open-browser 仅用于 --evidence 历史回放')
    if args.enable_real and args.evidence:
        p.error('--enable-real and --evidence are mutually exclusive')
    if args.enable_projects and not args.enable_real:
        p.error('--enable-projects requires --enable-real')
    if args.feedback and not args.enable_real:
        p.error('--feedback requires --enable-real')
    if args.enable_real and not re.fullmatch(r'sha256:[0-9a-f]{64}', args.image_id or ''):
        p.error('真实模式需要 --image-id sha256:<64位镜像摘要>')
    if not 0 <= args.port <= 65535:
        p.error('端口须在 0 到 65535 之间')
    if args.enable_real:
        from models.adapter import Config, ConfigError
        # Validate locally before creating a listener, recovering jobs, or contacting a model.
        try:
            Config.from_env(PROJECT_ROOT / '.env', model=args.model)
        except ConfigError as exc:
            p.error(str(exc))
        except (OSError, ValueError):
            p.error('无法读取本机模型配置。请对照 .env.example 检查 .env 的格式、编码和权限。')
        try:
            projects.verify_image(args.image_id)
        except projects.ImageUnavailable as exc:
            p.error(str(exc))
    # Both resources must be available before opening Store: opening an
    # existing database recovers unfinished tasks as interrupted.
    with ExitStack() as resources:
        try:
            server = resources.enter_context(LocalHTTPServer(('127.0.0.1', args.port), None))
        except OSError as exc:
            # Never open a different service that happens to own the preferred port.
            if not args.open_browser or exc.errno not in (errno.EADDRINUSE, 10048):
                p.error(f'无法监听 127.0.0.1:{args.port}，请检查端口占用或更换 --port')
            server = resources.enter_context(LocalHTTPServer(('127.0.0.1', 0), None))
            print(f'端口 {args.port} 已占用，回放改用 {server.server_port}。', flush=True)
        if args.data is None:
            args.data = (Path(resources.enter_context(TemporaryDirectory(prefix='autotest-replay-')))
                         if args.open_browser else PROJECT_ROOT / 'artifacts/web')
        try:
            resources.enter_context(data_lease(args.data))
        except ValueError as exc:
            p.error(str(exc))
        except OSError:
            p.error('无法访问任务目录或服务锁，请检查 --data 设置')
        mode = 'evidence' if args.evidence else ('real' if args.enable_real else 'demo')
        runner = None
        if args.enable_real:
            runner = real_runner(args.image_id, args.data / 'runs', model=args.model, feedback=args.feedback)
        project_runner = None
        if args.enable_projects:
            try:
                project_runner = projects.project_runner(args.data / 'project-runs', model=args.model)
            except projects.ImageUnavailable as exc:
                p.error(str(exc))
            except (ValueError, OSError, subprocess.SubprocessError):
                p.error('项目版本或资源核验失败。请检查五个本地仓库、Git 标签和已审核依赖。')
        archive = None
        if args.evidence:
            from web.project_archive import load_archive
            try:
                archive = load_archive()
            except (ValueError, OSError, KeyError, TypeError):
                print('项目测试回执校验失败，未加载该批记录。九例与五项目实验独立校验。', flush=True)
        app = Application(Store(args.data / 'tasks.sqlite3'), mode=mode, runner=runner,
                          project_runner=project_runner, archive=archive)
        resources.callback(app.close)
        server.RequestHandlerClass = handler(app)
        if args.evidence:
            import_saved_evidence(app.store)
        else:
            app.start()
        print(f'http://127.0.0.1:{server.server_port}  mode={app.mode}', flush=True)
        if project_runner:
            print(f'http://127.0.0.1:{server.server_port}/projects  enabled', flush=True)
        if args.open_browser:
            import webbrowser
            try:
                opened = webbrowser.open_new_tab(f'http://127.0.0.1:{server.server_port}/')
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                print('未能自动打开浏览器，请手动打开上方本机地址。', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
