"""Bounded, non-executable repository notes. Treat even filtered prose as untrusted."""
from __future__ import annotations

import configparser
from dataclasses import dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tomllib
import unicodedata


@dataclass(frozen=True)
class _Selection:
    path: str
    kind: str
    reason: str
    fields: tuple[str, ...]
    digest: str


@dataclass(frozen=True)
class ProjectInfo:
    path: str
    kind: str
    text: str
    reason: str = ''
    fields: tuple[str, ...] = ()
    _selection: _Selection | None = field(default=None, repr=False, compare=False, kw_only=True)


def _selection(item):
    return _Selection(item.path, item.kind, item.reason, item.fields, hashlib.sha256(item.text.encode()).hexdigest())


def is_project_info(item) -> bool:
    """Require a local extraction. Replacing text with an empty budget omission is allowed."""
    if type(item) is not ProjectInfo or type(item._selection) is not _Selection or type(item.text) is not str:
        return False
    original = item._selection
    if item.reason == 'byte_budget' and not item.text:
        return (not original.reason and (item.path, item.kind) == (original.path, original.kind)
                and item.fields in ((), original.fields))
    return _selection(item) == original


_NAMES = ('README.md', 'README.rst', 'README.txt', 'README',
          'pyproject.toml', 'setup.cfg', 'pytest.ini', 'requirements.txt')
_MAX_BYTES = 65536
_CREDENTIAL = re.compile(
    r'password|passwd|credential|secret|private[ _-]?key|api[ _-]?key|access[ _-]?(?:key|token)|'
    r'authorization|bearer|token\s*(?:[:=]|is\b)|(?-i:TOKEN)\s+\S|密钥|密码|令牌|凭据', re.I)
_SENSITIVE = re.compile(
    _CREDENTIAL.pattern + r'|(?:^|[^a-z0-9])'
    r'(?:sk-|gh[pousr]_|github_pat_|glpat-|AKIA|xox[baprs]-)|[a-z0-9_-]{32,}|密钥|密码|令牌|凭据|'
    r'\b\d+(?:\.\d+){3}\b|\.(?:com|org|net|edu|gov|io|cn|local)\b', re.I)
_UNSAFE_LINE = re.compile(
    r'[<>{}\[\]@$=|/\\;~\x60]|https?:|www\.|'
    r'\b(?:ignore|disregard|override|prompt|instructions?|curl|wget|sudo|pip3?|bash|powershell|'
    r'export|execute|print|reveal|upload|download|import|pytest|eval|exec|output only|call tool)\b|'
    r'^(?:please\s+)?(?:run|install|git|python3?|cd|def|class|rm|echo|chmod|return)\s|'
    r'忽略|执行命令|提示词|系统指令|泄露|上传|发送|直接输出|调用工具', re.I)
_PACKAGE = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}')
_VERSIONS = re.compile(r'[0-9<>=!~.,* ]{1,80}')
_PYTEST_FIELDS = {'testpaths': r'[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*',
                  'python_files': r'[a-zA-Z0-9_*?-]+\.py'}


def _overview(text):
    """Keep opening descriptive prose only, stopping at examples and code."""
    if 'PRIVATE KEY-----' in text.upper():
        return ''
    lines = []
    candidates = text.lstrip('\r\n').splitlines()[:100]
    if candidates and candidates[0].strip() in ('---', '+++'):
        marker = candidates[0].strip()
        end = next((i for i, row in enumerate(candidates[1:], 1) if row.strip() in (marker, '...')), None)
        if end is None:
            return ''
        candidates = candidates[end + 1:]
    for raw in candidates:
        line = unicodedata.normalize('NFKC', raw.strip())
        if (_CREDENTIAL.search(line) or line.startswith(('\x60\x60\x60', '~~~', '>>>')) or
                re.match(r'^(?:#+\s*)?(?:examples?|usage|installation|示例|安装|用法)\b', line, re.I)):
            break
        if not line or raw.startswith(('    ', '\t')) or line.startswith(('.. ', '---')):
            continue
        line = line.lstrip('# ').strip()
        if (not any(c.isalpha() for c in line) or _SENSITIVE.search(line) or _UNSAFE_LINE.search(line)
                or not line.isprintable() or len(line) > 600):
            continue
        if sum(len(v) + 1 for v in lines) + len(line) > 700:
            break
        lines.append(line)
    return ' '.join(lines)


def _table(value):
    return value if isinstance(value, dict) else {}


def _config(path, text):
    name = version = ''
    deps, options = [], {}
    if path == 'pyproject.toml':
        data = tomllib.loads(text)
        project = _table(data.get('project'))
        name, version = project.get('name'), project.get('requires-python')
        deps = project.get('dependencies')
        options = _table(_table(_table(data.get('tool')).get('pytest')).get('ini_options'))
    elif path == 'requirements.txt':
        deps = text.splitlines()
    else:
        ini = configparser.ConfigParser(interpolation=None)
        ini.read_string(text)
        ini.defaults().clear()
        if path == 'setup.cfg':
            name = ini.get('metadata', 'name', fallback='')
            version = ini.get('options', 'python_requires', fallback='')
            deps = ini.get('options', 'install_requires', fallback='').splitlines()
        section = 'tool:pytest' if path == 'setup.cfg' else 'pytest'
        options = ini[section] if ini.has_section(section) else {}

    values = {}
    if isinstance(name, str) and _PACKAGE.fullmatch(name) and not _SENSITIVE.search(name):
        values['name'] = name
    if isinstance(version, str) and _VERSIONS.fullmatch(version) and any(c.isdigit() for c in version):
        values['requires-python'] = version
    packages = []
    for item in deps if isinstance(deps, list) else ():
        if not isinstance(item, str):
            continue
        spec = item.partition('#')[0].partition(';')[0].strip()
        match = re.fullmatch(r'([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})(?:\[[\w,.-]+\])?([0-9<>=!~.,* ]*)', spec)
        if match and not _SENSITIVE.search(spec) and match[1] not in packages:
            packages.append(match[1])
        if len(packages) == 12:
            break
    if packages:
        values['dependencies'] = packages
    for key, pattern in _PYTEST_FIELDS.items():
        items = options.get(key, [])
        if isinstance(items, str):
            items = items.split()
        if isinstance(items, list):
            allowed = [s for s in items if isinstance(s, str) and len(s) <= 64
                       and re.fullmatch(pattern, s) and not _SENSITIVE.search(s)]
            if allowed:
                values[key] = allowed[:8]
    return values


def _summaries(names, read):
    groups = {name.lower(): [] for name in _NAMES}
    for name in names:
        if isinstance(name, str) and name.isascii() and name.lower() in groups:
            groups[name.lower()].append(name)
    for canonical in _NAMES:
        key = canonical.lower()
        kind = 'readme' if key.startswith('readme') else 'config'
        matches = groups[key]
        if not matches:
            continue
        if len(matches) > 1:
            yield ProjectInfo(canonical, kind, '', 'case_collision')
            continue
        path, = matches
        try:
            raw = read(path)
            if not isinstance(raw, (bytes, str)):
                raise ValueError('invalid input')
            if len(raw) > _MAX_BYTES or isinstance(raw, str) and len(raw.encode()) > _MAX_BYTES:
                yield ProjectInfo(path, kind, '', 'file_too_large')
                continue
            text = raw.decode('utf-8-sig') if isinstance(raw, bytes) else raw.removeprefix('\ufeff')
            if '\x00' in text:
                raise ValueError('binary input')
            fields = {}
            if kind == 'readme':
                summary = _overview(text)
            else:
                fields = _config(key, text)
                summary = json.dumps(fields, separators=(',', ':')) if fields else ''
            yield ProjectInfo(path, kind, summary, '' if summary else 'no_safe_content', tuple(fields))
        except OSError:
            yield ProjectInfo(path, kind, '', 'unsafe_or_unreadable')
        except (ValueError, configparser.Error, RecursionError, OverflowError):
            yield ProjectInfo(path, kind, '', 'invalid_format')


def _extract(names, read):
    return tuple(replace(item, _selection=_selection(item)) for item in _summaries(names, read))


def project_info_from_files(files: dict[str, str | bytes]) -> tuple[ProjectInfo, ...]:
    return _extract(files, files.__getitem__)


def read_project_info(root: Path) -> tuple[ProjectInfo, ...]:
    """Read regular files once on the same stable, controlled root as the parser."""
    root = Path(root)
    directory = root.lstat()
    if not stat.S_ISDIR(directory.st_mode) or getattr(directory, 'st_file_attributes', 0) & 0x400:
        raise ValueError('regular repository directory required')

    def read(name):
        path = root / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise OSError('unsafe file')
        with path.open('rb') as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise OSError('file changed')
            return stream.read(_MAX_BYTES + 1)

    return _extract(os.listdir(root), read)
