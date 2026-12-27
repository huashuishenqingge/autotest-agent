"""Local P07 task service. Run: python -m web.server --port 8765."""
import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from difflib import unified_diff
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import threading
import time
from urllib.parse import urlsplit, parse_qs
import uuid

from repair.fixtures import load_cases, PROJECT_ROOT

STATIC = Path(__file__).parent / 'static'
STATIC_ROUTES = {
    '/': ('index.html', 'text/html'),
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

    def create(self, case_id, mode):
        task_id = uuid.uuid4().hex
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

    def summaries(self, limit=25, offset=0):
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or offset < 0:
            raise ValueError('invalid pagination')
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT id,case_id,mode,status,cancel,created,updated FROM tasks ORDER BY created DESC,id DESC LIMIT ? OFFSET ?', (limit, offset)).fetchall()
            total = db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
        return {'tasks': [dict(row) for row in rows], 'total': total, 'limit': limit, 'offset': offset}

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

    def claim(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT id FROM tasks WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE tasks SET status='running',updated=? WHERE id=?", (time.time(), row[0]))
        return self.get(row[0]) if row else None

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


DEMO_EXAMPLES = {
    'age_threshold': ('age > 18', 'age >= 18',
                      'is_adult 将刚满 18 岁的人判为未成年，比较条件应当包含 18 岁。'),
    'take_first': ('min(n, len(items)) - 1', 'min(n, len(items))',
                   'take_first 多减了 1，取前 3 个元素时只返回 2 个。保留列表长度上限即可。'),
    'sum_inclusive': ('range(1, n)', 'range(1, n + 1)',
                      'sum_inclusive 漏加了最后一项。求 1 到 3 的和应得到 6，循环上限需加 1。'),
}


def demo_runner(task, cancelled):
    for _ in range(8):
        if cancelled():
            return {'status': 'cancelled', 'evidence': 'simulated'}
        time.sleep(.1)
    key = task['case_id']
    old, new, diagnosis = DEMO_EXAMPLES[key]
    case = next(case for case in load_cases()[0] if case['id'] == key)
    source = case['sources']['app.py']
    if source.count(old) != 1:
        raise ValueError('demo no longer matches the reviewed source')
    diff = unified_diff(source.splitlines(), source.replace(old, new).splitlines(),
                        fromfile='a/app.py', tofile='b/app.py', lineterm='')
    return {'status': 'verified', 'evidence': 'simulated',
            'logs': [f'模拟演示 · {key}', '已载入示例测试与补丁。未调用模型或容器。'],
            'tests': '\n'.join(case['new_tests'].values()),
            'diagnosis': '模拟演示 · ' + diagnosis,
            'diff': '\n'.join(diff) + '\n',
            'coverage': None}


def real_runner(image_id, artifact_root, *, model=None, feedback=False):
    from models.adapter import Config, Budget, ModelClient
    from workflow.orchestrator import run_case, feedback_case
    cases, validation, _ = load_cases()
    by_id = {c['id']: c for c in cases}

    def run(task, cancelled):
        if cancelled():
            return {'status': 'cancelled', 'evidence': 'real', 'coverage': {}}
        config = Config.from_env(PROJECT_ROOT / '.env')
        if model:
            config = replace(config, model=model)
        client = ModelClient(config,
                             Budget(PROJECT_ROOT / 'artifacts/model-budget.json', max_attempts=None),
                             thinking_mode='disabled')
        if client.config.model not in client.list_models():
            raise ValueError('model not authorized')
        case = dict(by_id[task['case_id']], require_coverage=feedback)
        result = run_case(case, validation[task['case_id']], client=client,
                          image_id=image_id, artifact_root=artifact_root, cancelled=cancelled)
        child = None
        status = result['status']
        logs = []
        if feedback and status == 'verified':
            if cancelled():
                status = 'cancelled'
                logs.append('父任务已验证。收到停止请求，未启动覆盖率反馈子任务。')
            else:
                child = run_case(feedback_case(case, result), validation[task['case_id']], client=client,
                                 image_id=image_id, artifact_root=artifact_root, cancelled=cancelled)
                status = child['status']
        base = Path(artifact_root).resolve()
        def collect(value):
            if isinstance(value, dict):
                location = value.get('artifact_directory')
                if isinstance(location, str) and len(logs) < 30:
                    directory = Path(location).resolve()
                    if directory.is_relative_to(base) and directory != base:
                        from execution.proposals import checked_path
                        try:
                            file = checked_path(base, str(directory.relative_to(base) / 'log.txt').replace('\\', '/'))
                            with file.open('rb') as stream:
                                text = stream.read(65536).decode('utf-8', errors='replace')
                            logs.append(str(directory.relative_to(base)) + '\n' + text)
                        except (OSError, ValueError):
                            logs.append('执行日志不可读取')
                for child in value.values():
                    collect(child)
            elif isinstance(value, (tuple, list)):
                for child in value:
                    collect(child)
        collect(result)
        if child:
            collect(child)
        output = {'evidence': 'real', 'workflow': result, 'status': status,
                  'coverage': result.get('coverage', {}), 'feedback_child': child, 'logs': logs}
        client.ensure_safe(output)
        return output
    return run


class Application:
    def __init__(self, store, *, mode='demo', runner=None):
        self.store = store
        self.mode = mode
        self.runner = runner or demo_runner
        self.token = secrets.token_urlsafe(32)
        self.cases = [c['id'] for c in load_cases()[0]]
        self.stop = threading.Event()
        self.thread = None
        self.submit_lock = threading.Lock()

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

    def cancel(self, task_id):
        # An outstanding HTTP request must not mutate the database after the
        # worker has stopped or the data directory has changed hands.
        with self.submit_lock:
            if self.mode == 'evidence' or self.stop.is_set():
                raise ValueError('task cancellation unavailable')
            return self.store.cancel(task_id)

    def start(self):
        self.thread = threading.Thread(target=self.work, daemon=False)
        self.thread.start()

    def work(self):
        while not self.stop.is_set():
            task = self.store.claim()
            if task is None:
                self.stop.wait(.15)
                continue
            try:
                result = self.runner(task, lambda: self.stop.is_set() or bool(self.store.get(task['id'])['cancel']))
                # Output bound applies before database persistence and download.
                if len(json.dumps(result).encode()) > 4_000_000:
                    raise ValueError('result too large')
            except Exception:
                result = {'status': 'failed', 'evidence': self.mode,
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
            self.end_headers()
            self.wfile.write(payload)

        def boundary(self, write=False):
            expected = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != expected:
                self.send(403, {'error': '仅允许本机地址'})
                return False
            origin = self.headers.get('Origin')
            if origin is not None and origin != 'http://' + expected:
                self.send(403, {'error': '拒绝跨站请求'})
                return False
            token = self.headers.get('X-Task-Token', '')
            if write and (not token.isascii() or len(token) > 256 or not secrets.compare_digest(token, app.token)):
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
                return self.send(200, {'schema': 1, 'mode': app.mode, 'cases': app.cases, 'token': app.token, 'can_submit': app.mode != 'evidence'})
            if path == '/api/tasks':
                try:
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=2)
                    if set(query) - {'limit', 'offset'} or any(len(v) != 1 for v in query.values()):
                        raise ValueError('invalid query')
                    return self.send(200, app.store.summaries(int(query.get('limit', ['25'])[0]), int(query.get('offset', ['0'])[0])))
                except ValueError:
                    return self.send(400, {'error': '分页参数无效'})
            match = re.fullmatch(r'/api/tasks/([a-f0-9]{32})(/download)?', path)
            if match:
                try:
                    return self.send(200, app.store.get(match[1]), download=bool(match[2]))
                except KeyError:
                    return self.send(404, {'error': '任务不存在'})
            self.send(404, {'error': '地址不存在'})

        def do_POST(self):
            # Consume only a bounded body before returning an HTTP error. Closing
            # with unread request bytes can reset the connection on Windows.
            try:
                size = int(self.headers.get('Content-Length', '0'))
                payload = b''
                if 0 < size <= 4096:
                    deadline = time.monotonic() + 5
                    while len(payload) < size:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('request body deadline exceeded')
                        self.connection.settimeout(remaining)
                        chunk = self.rfile.read1(size - len(payload))
                        if not chunk:
                            break
                        payload += chunk
            except (ValueError, OSError):
                size, payload = 0, b''
            if not self.boundary(True):
                return
            try:
                if not 0 < size <= 4096 or self.headers.get('Content-Type') != 'application/json':
                    raise ValueError()
                from models.adapter import strict_json
                body = strict_json(payload.decode('utf-8'))
                path = urlsplit(self.path).path
                if path == '/api/tasks':
                    return self.send(202, app.submit(body))
                match = re.fullmatch(r'/api/tasks/([a-f0-9]{32})/cancel', path)
                if match and body == {}:
                    return self.send(200, app.cancel(match[1]))
                self.send(404, {'error': '地址不存在'})
            except KeyError:
                self.send(404, {'error': '任务不存在'})
            except (ValueError, TypeError, UnicodeError):
                self.send(400, {'error': '请求格式无效，请选择已审核任务'})
    return Handler



def import_saved_evidence(store):
    """Import only the reviewed, frozen P06 bundle; never fetch browser paths."""
    import hashlib
    data = (PROJECT_ROOT / 'evidence/p06-real-workflow.json').read_bytes()
    saved = json.loads(data)
    if saved.get('schema') != 1 or saved['fixture_manifest'] != load_cases()[2]:
        raise ValueError('saved evidence schema or fixture manifest mismatch')
    digest = hashlib.sha256(data).hexdigest()
    child = saved.get('feedback_child')
    parents = {row['task_id']: row for row in saved['cases']}
    if len(parents) != len(saved['cases']):
        raise ValueError('duplicate reviewed evidence identity')
    if child is not None:
        parent = parents.get(child.get('parent_task_id'))
        if (not parent or child['task_id'] in parents
                or child['case_id'] != parent['case_id'] + '-coverage-child'):
            raise ValueError('invalid feedback parent')
    rows = saved['cases'] + ([child] if child is not None else [])
    # Publish the linked parent and child atomically, including on reimport.
    with store.connect() as db:
        for row in rows:
            if row['status'] != 'verified' or not re.fullmatch(r'[a-f0-9]{32}', row['task_id']):
                raise ValueError('invalid reviewed evidence identity')
            output = {'status': row['status'], 'evidence': 'saved-real', 'workflow': row,
                      'feedback_child': child if child and child['parent_task_id'] == row['task_id'] else None,
                      'coverage': row.get('coverage', {}), 'bundle_sha256': digest,
                      'notice': 'P06历史真实运行证据，只读展示，本机未重新执行。',
                      'logs': ['已载入P06历史真实证据。原执行日志位于原开发机，不将其宿主路径作为可下载文件。']}
            now = time.time()
            existing = db.execute('SELECT mode FROM tasks WHERE id=?', (row['task_id'],)).fetchone()
            if existing and existing[0] != 'evidence':
                raise ValueError('saved evidence ID conflicts with an existing task')
            db.execute('INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?)',
                       (row['task_id'], row['case_id'], 'evidence', 'succeeded', 0, now, now, json.dumps(output)))


class LocalHTTPServer(ThreadingHTTPServer):
    # On Windows, HTTPServer's default SO_REUSEADDR allows *two* listeners
    # with overlapping addresses. Keep the normal fast restart on Unix.
    allow_reuse_address = os.name != 'nt'
    allow_reuse_port = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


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
    p.add_argument('--data', type=Path, default=PROJECT_ROOT / 'artifacts/web')
    p.add_argument('--enable-real', action='store_true')
    p.add_argument('--image-id')
    p.add_argument('--model', help='explicit authorized model override; does not change .env')
    p.add_argument('--feedback', action='store_true', help='run a coverage child after a verified parent')
    p.add_argument('--evidence', action='store_true', help='view fixed saved real P06 evidence without executing')
    args = p.parse_args()
    if args.enable_real and args.evidence:
        p.error('--enable-real and --evidence are mutually exclusive')
    if args.feedback and not args.enable_real:
        p.error('--feedback requires --enable-real')
    if args.enable_real and not re.fullmatch(r'sha256:[0-9a-f]{64}', args.image_id or ''):
        p.error('真实模式需要 --image-id sha256:<64位镜像摘要>')
    if not 0 <= args.port <= 65535:
        p.error('端口须在 0 到 65535 之间')
    # Both resources must be available before opening Store: opening an
    # existing database recovers unfinished tasks as interrupted.
    with ExitStack() as resources:
        try:
            server = resources.enter_context(LocalHTTPServer(('127.0.0.1', args.port), None))
        except OSError:
            p.error(f'无法监听 127.0.0.1:{args.port}，请检查端口占用或更换 --port')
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
        app = Application(Store(args.data / 'tasks.sqlite3'), mode=mode, runner=runner)
        resources.callback(app.close)
        server.RequestHandlerClass = handler(app)
        if args.evidence:
            import_saved_evidence(app.store)
        else:
            app.start()
        print(f'http://127.0.0.1:{server.server_port}  mode={app.mode}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
