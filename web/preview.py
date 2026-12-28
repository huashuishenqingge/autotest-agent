"""Stateless ZIP preview. No extract, import, model, Git command or task creation."""
import ast
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import unicodedata
import zipfile
import zlib

if __name__ == '__main__':
    # -I omits cwd. Only the installed application root supplies our parser.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repository.parser import CONFIG_FILES, EXCLUDED_DIRS, python_kind
from workflow.state import relative_path

MAX_UPLOAD = 4 * 1024 * 1024
MAX_MEMBER = 1024 * 1024
MAX_PYTHON = 256 * 1024  # Only for static inspection. Never used as an execution allowance.
MAX_EXPANDED = 12 * 1024 * 1024
MAX_ENTRIES = 512
MAX_FUNCTIONS = 2000
MAX_RESPONSE = 1_500_000
SLOTS = threading.BoundedSemaphore(2)

_BAD = '无法读取 ZIP。请检查归档是否完整，使用标准压缩或存储格式且不要加密。'
_PATH = 'ZIP 含不安全、重复或冲突的路径，或包含链接及特殊文件。'
_SIZE = 'ZIP 超出限制。压缩包不超过 4 MiB，最多 512 项，单项 1 MiB，解压总计 12 MiB，压缩比不超过 200。'
_INDEX = '目录过大。请只打包要查看的模块，最多预览 2,000 个函数。'
_EMPTY = '未找到可预览的 Python 文件，请选择包含 .py 源码或测试的 ZIP。'
_ERRORS = {_BAD, _PATH, _SIZE, _INDEX, _EMPTY}


def sample_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(zipfile.ZipInfo('delivery.py'),
                         'def delivery_fee(total):\n    return 0 if total >= 50 else 6\n')
        archive.writestr(zipfile.ZipInfo('tests/test_delivery.py'),
                         'from delivery import delivery_fee\n\ndef test_delivery_fee():\n'
                         '    assert delivery_fee(49) == 6\n    assert delivery_fee(50) == 0\n')
    return buffer.getvalue()


def _validated_members(archive):
    members = archive.infolist()
    if len(members) > MAX_ENTRIES or sum(z.file_size for z in members) > MAX_EXPANDED:
        raise ValueError(_SIZE)
    names, files, parents = set(), set(), set()
    for item in members:
        if item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(_BAD)
        if item.file_size > MAX_MEMBER or item.file_size > 200 * item.compress_size:
            raise ValueError(_SIZE)
        path = item.filename.removesuffix('/')
        mode = stat.S_IFMT(item.external_attr >> 16)
        if (item.orig_filename != item.filename or len(path) > 240 or path.count('/') > 24
                or any(unicodedata.category(ch) in {'Cc', 'Cf', 'Cs', 'Zl', 'Zp'} for ch in path)
                or mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                or item.external_attr & 0x400 or (item.is_dir() and item.file_size)):
            raise ValueError(_PATH)
        try:
            relative_path(path)
        except ValueError:
            raise ValueError(_PATH) from None
        key = unicodedata.normalize('NFC', path).casefold()
        folders = {key[:i] for i, ch in enumerate(key) if ch == '/'}
        if key in names or files.intersection(folders) or (not item.is_dir() and key in parents):
            raise ValueError(_PATH)
        names.add(key)
        parents.update(folders)
        if not item.is_dir():
            files.add(key)
    return sorted(members, key=lambda z: z.filename)


def _functions(tree, remaining):
    found = []
    stack = [(tree, '')]
    while stack:
        node, prefix = stack.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            if len(name) > 240:
                raise ValueError(_INDEX)
            if not isinstance(node, ast.ClassDef):
                if len(found) >= remaining:
                    raise ValueError(_INDEX)
                found.append({'name': name, 'line': node.lineno, 'end_line': node.end_lineno,
                              'async': isinstance(node, ast.AsyncFunctionDef)})
            prefix = name + '.'
        stack.extend((child, prefix) for child in ast.iter_child_nodes(node))
    return sorted(found, key=lambda f: f['line'])


def inspect_zip(data: bytes) -> dict:
    """Worker implementation. Return names and locations only, never source lines."""
    if len(data) > MAX_UPLOAD:
        raise ValueError(_SIZE)
    modules, issues, ignored, remaining = [], [], 0, MAX_FUNCTIONS
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for item in _validated_members(archive):
                with archive.open(item) as stream:
                    raw = stream.read(MAX_MEMBER + 1)
                if len(raw) != item.file_size:
                    raise ValueError(_BAD)
                if item.is_dir():
                    continue
                path = item.filename
                *folders, name = path.split('/')
                if (not name.endswith('.py') or name.startswith('.') or name.casefold() in CONFIG_FILES
                        or any(p.startswith('.') or p.casefold() in EXCLUDED_DIRS for p in folders)):
                    ignored += 1
                    continue
                if len(raw) > MAX_PYTHON:
                    issues.append(dict(path=path, reason='size'))
                    continue
                try:
                    tree = ast.parse(raw.decode('utf-8-sig'))
                except UnicodeDecodeError:
                    issues.append(dict(path=path, reason='encoding'))
                    continue
                except (SyntaxError, ValueError, RecursionError, OverflowError):
                    issues.append(dict(path=path, reason='syntax'))
                    continue
                functions = _functions(tree, remaining)
                remaining -= len(functions)
                modules.append(dict(path=path, kind=python_kind(path), functions=functions))
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, UnicodeError, zlib.error, NotImplementedError):
        raise ValueError(_BAD) from None
    if not modules and not issues:
        raise ValueError(_EMPTY)
    return dict(schema='p08d6-preview-v1', modules=modules, issues=issues, ignored=ignored)


def preview_zip(data: bytes) -> dict:
    """Keep parser failures and deep syntax trees outside the web process."""
    if len(data) > MAX_UPLOAD:
        raise ValueError(_SIZE)
    if not SLOTS.acquire(blocking=False):
        raise ValueError('当前预览较多，请稍后再试。')
    try:
        env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
        output = subprocess.run([sys.executable, '-I', '-B', '-S', '-X', 'utf8', str(Path(__file__).resolve())],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, timeout=6)
        if output.returncode or len(output.stdout) > MAX_RESPONSE:
            raise ValueError(_BAD)
        result = json.loads(output.stdout)
        if 'error' in result:
            raise ValueError(result['error'] if result['error'] in _ERRORS else _BAD)
        return result
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        raise ValueError('预览未能在限定时间内完成，请缩小归档后重试。') from None
    finally:
        SLOTS.release()


if __name__ == '__main__':
    try:
        response = inspect_zip(sys.stdin.buffer.read(MAX_UPLOAD + 1))
        encoded = json.dumps(response, ensure_ascii=False).encode('utf-8')
        if len(encoded) > MAX_RESPONSE:
            raise ValueError(_INDEX)
    except ValueError as exc:
        encoded = json.dumps({'error': str(exc) if str(exc) in _ERRORS else _BAD}).encode()
    sys.stdout.buffer.write(encoded)
