"""Quality supplement for accepted V2 test suites, independent of model generation."""
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import re
import xml.etree.ElementTree as ET

from execution.results import _assertion_failure
from workflow.state import Policy


def sha(raw):
    return hashlib.sha256(raw.encode() if isinstance(raw, str) else raw).hexdigest()


@dataclass(frozen=True)
class Reference:
    row: dict
    number: int
    files: tuple
    original: dict
    mutant: dict | None

    @property
    def key(self):
        return f"{self.row['index']:03d}-{self.number}"

    @property
    def new_files(self):
        return tuple(f for f in self.files if f['round'] == self.number)

    @property
    def policy(self):
        return Policy(max_fix_attempts=1 if self.row['group'] == 'B1' else 3)


def references(data):
    """Only accepted rounds, including first rounds followed by a rejected second reply."""
    seen = set()
    for row in data.rows:
        runs = {r['label']: data.runs[r['run_id']] for r in row['execution_refs']}
        if len(runs) != len(row['execution_refs']):
            raise ValueError('Duplicate stage')
        sid = row['slot_id']
        files = []
        for step in row['generation_rounds']:
            n = step['round']
            original = runs.get(f'reference-{n}')
            mutant = runs.get(f'round-{n}')
            added = [f for f in data.tests.get(sid, ()) if f['round'] == n]
            if not original:
                if added or mutant or step['status'] != 'generation_failed':
                    raise ValueError('Missing reference')
                continue
            files.extend(added)
            suite = Reference(row, n, tuple(files), original, mutant)
            if (not added or [f['path'] for f in added] != step['generated_paths']
                    or bool(mutant) != (original['failure_kind'] is None)
                    or suite.key in seen or not original['snapshot_manifest_verified']):
                raise ValueError('Inconsistent reference record')
            seen.add(suite.key)
            yield suite
        if len(files) != len(data.tests.get(sid, ())):
            raise ValueError('Unattributed files')



def fingerprint(value):
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':')))


def generated(xml, *, details=None):
    """Preserve the full pytest class and parameter name, not error messages or durations."""
    if len(xml) > 2_000_000 or b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
        raise ValueError('Unsafe JUnit')
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError('Malformed JUnit') from exc
    if root.tag not in ('testsuite', 'testsuites'):
        raise ValueError('Missing JUnit suites')
    nodes, excerpts, seen = [], {}, set()
    for case in root.iter('testcase'):
        cls, name = case.get('classname', ''), case.get('name', '')
        if not cls.startswith('tests.generated.'):
            continue
        markers = [c for c in case if c.tag in ('failure', 'skipped', 'error')]
        if not name or (cls, name) in seen or len(markers) > 1:
            raise ValueError('Ambiguous generated test identity or result')
        seen.add((cls, name))
        outcome = markers[0].tag if markers else 'pass'
        if outcome == 'failure':
            failure, = markers
            message = ' '.join(failure.get('message', '').split())
            kind = message.partition(':')[0]
            if not re.fullmatch(r'[a-zA-Z_][\w.]{0,95}', kind):
                kind = 'other'
            outcome = 'assertion' if _assertion_failure(failure) else 'exception:' + kind
            # Archive has already been redacted. One short example per distinct failure kind.
            excerpts.setdefault(outcome, [cls, name, message[:180]])
            if details is not None:
                details[cls, name, outcome] = message[:180]
        nodes.append([cls, name, outcome])
    return sorted(nodes), excerpts


def file_nodes(nodes, path):
    module = path.removesuffix('.py').replace('/', '.')
    return [v for v in nodes if v[0] == module or v[0].startswith(module + '.')]


def observations(nodes):
    return Counter(outcome.partition(':')[0] for _, _, outcome in nodes)


def collected(nodes):
    return bool(nodes) and not observations(nodes)['error']


def stability(runs, executed):
    if len(runs) != 3:
        raise ValueError('Expected the archive and two independent replays')
    if any(not r['cleanup_ok'] or r['exit_code'] not in (0, 1) for r in runs):
        return 'incomplete'
    if any(r['unapproved_skips'] for r in runs):
        return 'unapproved_skip'
    if len({(r['generated_sha256'], r['current_kind'], r['exit_code']) for r in runs}) != 1:
        return 'changed'
    if not executed:
        return 'not_executed'
    return 'stable_pass' if runs[0]['exit_code'] == 0 and not runs[0]['current_kind'] else 'stable_failure'


def hits(reference, mutant):
    passed = {(c, n) for c, n, k in reference if k == 'pass'}
    return passed & {(c, n) for c, n, k in mutant if k == 'assertion'}


def structure(content):
    """Count explicit syntax, without claiming a correct oracle from syntactic presence."""
    counts = dict.fromkeys(('functions', 'asserts', 'raises', 'unchecked', 'constants', 'same_expression'), 0)
    for fn in ast.walk(ast.parse(content)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith('test'):
            continue
        counts['functions'] += 1
        checks = [n.test for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        raises = sum(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr == 'raises' and isinstance(n.func.value, ast.Name)
                     and n.func.value.id == 'pytest' for n in ast.walk(fn))
        counts['asserts'] += len(checks)
        counts['raises'] += raises
        counts['unchecked'] += int(not checks and not raises)
        counts['constants'] += sum(isinstance(t, ast.Constant) for t in checks)
        counts['same_expression'] += sum(
            isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq)
            and ast.dump(t.left) == ast.dump(t.comparators[0]) for t in checks)
    return counts
