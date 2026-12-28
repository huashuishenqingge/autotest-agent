"""Compare complete, visible pytest failures without rewriting their evidence."""
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from execution.results import _assertion_failure
from workflow.state import TestRun


VERSION = 'p08d3-reproduction-v1'


@dataclass(frozen=True, order=True)
class _Assertion:
    module: str
    name: str
    kind: str
    message: str
    trace: str


@dataclass(frozen=True)
class Observation:
    run: TestRun
    rejection: str = ''
    sha256: str = ''
    inventory: tuple = ()
    failures: tuple[_Assertion, ...] = ()

    def excerpts(self):
        # Keep even whitespace inside actual assertion values. No display
        # normalization, dynamic placeholders or second read of the report.
        return tuple((f.module, f.name, f.message, f.trace) for f in self.failures)


def observe(result):
    """Read each sanitized report once. Unusable evidence cannot establish a match."""
    run = result.run
    if not result.cleanup_ok:
        return Observation(run, 'cleanup_failed')
    if not run.repairable_assertion or run.exit_code != 1 or run.failed < 1 or run.errors:
        return Observation(run, 'not_repairable')
    digest = ''
    try:
        path = Path(result.artifact_directory) / 'junit.xml'
        if path.is_symlink() or not path.is_file():
            raise ValueError
        with path.open('rb') as stream:
            data = stream.read(2_000_001)
        if len(data) > 2_000_000 or b'\0' in data or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
            raise ValueError
        digest = hashlib.sha256(data).hexdigest()
        root = ET.fromstring(data)
        if root.tag not in ('testsuites', 'testsuite'):
            raise ValueError
        cases = root.findall('testcase' if root.tag == 'testsuite' else 'testsuite/testcase')
        if len(cases) != len(root.findall('.//testcase')):
            raise ValueError
        inventory, failures, seen = [], [], set()
        for case in cases:
            module, name = case.get('classname', ''), case.get('name', '')
            if not name or (module, name) in seen:
                raise ValueError
            seen.add((module, name))
            outcomes = [n for n in case if n.tag in ('failure', 'error', 'skipped')]
            status, skip = 'passed', ()
            if outcomes:
                node, = outcomes
                status = node.tag
                if status == 'skipped':
                    skip = (node.get('type', ''), node.get('message', ''), node.text or '')
                elif (status == 'failure' and module and not len(node) and _assertion_failure(node)
                      and (node.text or '').strip()):
                    failures.append(_Assertion(module, name, node.get('type', ''),
                                                node.get('message', ''), node.text or ''))
                else:
                    raise ValueError
            inventory.append((module, name, case.get('file', ''), case.get('line', ''), status, skip))
        counts = Counter(row[4] for row in inventory)
        if (counts['passed'], len(failures), counts['skipped']) != (run.passed, run.failed, run.skipped):
            raise ValueError
        for element in (root, *root.findall('testsuite')):
            for key, tag in (('tests', 'testcase'), ('failures', 'failure'), ('errors', 'error'), ('skipped', 'skipped')):
                if key in element.attrib and int(element.get(key)) != len(element.findall('.//' + tag)):
                    raise ValueError
        if (len(root.findall('.//failure')) != run.failed or len(root.findall('.//skipped')) != run.skipped
                or root.find('.//error') is not None):
            raise ValueError
        return Observation(run, '', digest, tuple(sorted(inventory)), tuple(sorted(failures)))
    except (OSError, ValueError, LookupError, ET.ParseError):
        return Observation(run, 'invalid_evidence', digest)


def compare(first, second, visible_tests):
    """Return an auditable decision, without storing raw values or model prompts."""
    a, b = first.run, second.run
    audit = {'version': VERSION, 'first_run_id': a.run_id, 'second_run_id': b.run_id,
             'first_junit_sha256': first.sha256, 'second_junit_sha256': second.sha256,
             'matched': False, 'rules': {}}
    if first.rejection or second.rejection:
        return dict(audit, reason=first.rejection or second.rejection)
    if a.run_id == b.run_id:
        return dict(audit, reason='reused_run')
    if a.snapshot_digest != b.snapshot_digest:
        return dict(audit, reason='snapshot_changed')
    if (a.passed, a.failed, a.skipped) != (b.passed, b.failed, b.skipped):
        return dict(audit, reason='counts_changed')
    if first.inventory != second.inventory:
        return dict(audit, reason='test_outcomes_changed')
    rules = Counter()
    for index, (left, right) in enumerate(zip(first.failures, second.failures, strict=True)):
        if left.kind != right.kind:
            return dict(audit, reason='failure_type_changed', difference_index=index)
        rule = 'exact' if left == right else _dynamic_rule(left, right, visible_tests)
        if not rule:
            return dict(audit, reason='assertion_changed', difference_index=index)
        rules[rule] += 1
    reason = 'exact' if rules['exact'] == a.failed else 'dynamic_values_only'
    return dict(audit, matched=True, reason=reason, rules=dict(rules))


class ReproductionGate:
    """Compare every refresh to the first failure. Never learn from a failed patch."""

    def __init__(self, result, snapshot_digest, visible_tests):
        self.initial = self.latest = observe(result)
        self.snapshot_digest = snapshot_digest
        self.visible_tests = visible_tests
        self.checks = []
        self.seen_ids = {result.run.run_id}

    def matches(self, result, stage):
        candidate = observe(result)
        first, second = ((candidate, self.initial) if stage == 'full_before' else (self.initial, candidate))
        check = compare(first, second, self.visible_tests)
        if result.run.run_id in self.seen_ids:
            check.update(matched=False, rules={}, reason='reused_run')
        elif self.initial.run.snapshot_digest != self.snapshot_digest:
            check.update(matched=False, rules={}, reason='snapshot_changed')
        self.seen_ids.add(result.run.run_id)
        self.checks.append(dict(check, stage=stage))
        if check['matched']:
            self.latest = second
        return check['matched']


# Only pytest's short assertion output may vary. The location, source fragment
# and complete trace apart from that output must be identical.
_FRAME = re.compile(r'(?P<path>[^:\n]+\.py):(?P<line>[1-9][0-9]{0,6}): in (?P<name>\w+)\n    (?P<code>assert [^\n]+)')


def _dynamic_rule(left, right, tests):
    head, separator, body = left.trace.partition('\nE   ')
    if (not separator or body != left.message.replace('\n', '\nE   ')
            or right.trace != head + separator + right.message.replace('\n', '\nE   ')):
        return None
    frame = _FRAME.fullmatch(head)
    if not frame or left.name.partition('[')[0] != frame['name']:
        return None
    path, line = frame['path'], int(frame['line'])
    module = path.removesuffix('.py').replace('/', '.')
    if left.module != module and not left.module.startswith(module + '.'):
        return None
    source = tests.get(path, '')
    lines = source.splitlines()
    if line > len(lines) or lines[line-1].strip() != frame['code']:
        return None
    if ' at 0x' in left.message:
        old = _object_display(left.message)
        if old and old == _object_display(right.message):
            return 'object_address'
    if 'uuid4' in source and _same_uuid_failure(left.message, right.message, source, frame['name'], line):
        return 'uuid4'
    return None


# Skip Python string/bytes literals, even when the string looks exactly like
# a default repr. Keep the class or generator name and every non-address byte.
_QUALIFIED = r'(?:\w+|<locals>|<genexpr>)(?:\.(?:\w+|<locals>|<genexpr>))*'
_DISPLAY = re.compile(
    r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|(?P<unclosed>['"])|"""
    rf'(?<![\w.])<(?:{_QUALIFIED} object|generator object {_QUALIFIED}) at (?P<address>0x[0-9a-f]{{1,16}})>')


def _object_display(message):
    if not message.startswith(('assert ', 'AssertionError: assert ')):
        return None
    aliases, parts = {}, []
    for index, line in enumerate(message.split('\n')):
        start = 0
        if not index or re.match(r'^ +\+ +where ', line):
            for match in _DISPLAY.finditer(line):
                if match['unclosed']:
                    return None
                if match['address']:
                    # A,A must never compare equal to B,C. No placeholder strings.
                    alias = aliases.setdefault(match['address'], len(aliases))
                    parts.append((line[start:match.start('address')], alias))
                    start = match.end('address')
        parts.append(line[start:])
    return parts if aliases else None


_UUID4 = re.compile(r"'([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})'")


def _assignment(statement):
    if (isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name) and isinstance(statement.value, ast.Call)):
        return statement.targets[0].id, statement.value
    return None, None


def _uuid_assertion(source, name, line):
    """Recognize a direct random input, conversion, then identity/type check.

    Deliberately exclude equality, literals, indirect factories, branches and
    reassignments. An unrelated uuid4() elsewhere does not authorize masking.
    """
    try:
        tree = ast.parse(source)
        fn, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        return None
    if not any(isinstance(n, ast.Import) and any(a.name == 'uuid' and not a.asname for a in n.names)
               for n in tree.body):
        return None
    reserved = {'uuid', 'isinstance', 'str'}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in reserved and not isinstance(node.ctx, ast.Load)
                or isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in reserved
                or isinstance(node, ast.arg) and node.arg in reserved
                or isinstance(node, ast.alias) and (node.asname in reserved or node.name == '*')
                or isinstance(node, ast.ImportFrom) and any((a.asname or a.name) in reserved for a in node.names)
                or isinstance(node, ast.Attribute) and node.attr == 'uuid4' and not isinstance(node.ctx, ast.Load)):
            return None
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    if len(body) < 3:
        return None
    value, factory = _assignment(body[0])
    result, call = _assignment(body[1])
    assertion = body[2]
    if (not value or not result or value == result or factory.args or factory.keywords
            or not isinstance(factory.func, ast.Attribute) or factory.func.attr != 'uuid4'
            or not isinstance(factory.func.value, ast.Name) or factory.func.value.id != 'uuid'
            or not call.args or not isinstance(call.args[0], ast.Name) or call.args[0].id != value
            or call.keywords or any(not isinstance(arg, ast.Constant) for arg in call.args[1:])
            or not isinstance(assertion, ast.Assert) or assertion.msg is not None or assertion.lineno != line):
        return None
    test = assertion.test
    if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Is)
            and isinstance(test.left, ast.Name) and test.left.id == result
            and isinstance(test.comparators[0], ast.Name) and test.comparators[0].id == value):
        return 'identity'
    negative = isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
    check = test.operand if negative else test
    if (not isinstance(check, ast.Call) or not isinstance(check.func, ast.Name) or check.func.id != 'isinstance'
            or len(check.args) != 2 or check.keywords or not isinstance(check.args[0], ast.Name)
            or check.args[0].id != result):
        return None
    expected = check.args[1]
    if negative and isinstance(expected, ast.Name) and expected.id == 'str':
        return 'not_string'
    if (not negative and isinstance(expected, ast.Attribute) and expected.attr == 'UUID'
            and isinstance(expected.value, ast.Name) and expected.value.id == 'uuid'):
        return 'uuid_type'
    return None


def _same_uuid_failure(first, second, source, name, line):
    predicate = _uuid_assertion(source, name, line)
    if not predicate:
        return False
    # Check the entire rendered assertion. Identity requires the *same* UUID
    # on both sides in each run; type checks inspect the type, never the ID.
    shapes = {
        'identity': "assert '{u}' is UUID('{u}')",
        'not_string': "assert not True\n +  where True = isinstance('{u}', str)",
        'uuid_type': ("assert False\n +  where False = isinstance('{u}', <class 'uuid.UUID'>)"
                      "\n +    where <class 'uuid.UUID'> = uuid.UUID"),
    }
    prefix = 'AssertionError: ' if first.startswith('AssertionError: ') else ''
    for message in (first, second):
        match = _UUID4.search(message)
        if not match or message != prefix + shapes[predicate].format(u=match[1]):
            return False
    return True
