"""Deterministic target-first excerpts; execution inventory remains complete."""
import ast
from dataclasses import asdict
import hashlib
from itertools import zip_longest
import json

from agents.generator import (SYSTEM as GENERATION_SYSTEM, GenerationProposalError,
                              decode_generation, validate_generation)
from experiments.functions import locate_function
from experiments import recheck_prompts
from models.adapter import ModelError
from repository.prompt_context import attach_project_info
from workflow.state import Failure, FailureKind, GenerateOutput

VERSION = 'p08-context-v2'
PROJECT_INFO_VERSION = 'p08-context-v3'
_PRE_HINT_LIMIT = 16000 - 1700
SCOPED_GENERATION_SYSTEM = (GENERATION_SYSTEM + '\nThe target_definition is an excerpt from its original '
                            'path/class; never treat it as a new standalone module. Related symbols are '
                            'signatures, not implementations.')


def encoded(value):
    return json.dumps(value, ensure_ascii=False)


def _segment(text, node, decorators=False):
    lines = text.encode('utf-8').splitlines(keepends=True)
    start_line = min([node.lineno] + [d.lineno for d in getattr(node, 'decorator_list', [])]) if decorators else node.lineno
    column = node.col_offset
    start = sum(map(len, lines[:start_line-1])) + column
    end = sum(map(len, lines[:node.end_lineno-1])) + node.end_col_offset
    return text.encode('utf-8')[start:end].decode('utf-8'), start_line


def _hint(value, target):
    """Spend the 1,500 characters on the target function, its file, then other files."""
    if value is None:
        return None
    result = {'files': {}, 'truncated': False}
    files = value.get('files', value)
    for path in sorted(files, key=lambda p: (p != target['path'], p)):
        gaps = {'missing_lines': [], 'missing_branches': []}
        result['files'][path] = gaps
        if len(encoded(result)) > 1500:
            del result['files'][path]
            result['truncated'] = True
            break
        local, other = ([], []), ([], [])
        for index, field in enumerate(gaps):
            for entry in sorted(files[path].get(field, ())):
                # Coverage.py uses the first coordinate for a branch's source.
                line = entry if field == 'missing_lines' else entry[0]
                in_scope = path == target['path'] and target['line'] <= line <= target['end_line']
                (local if in_scope else other)[index].append(entry)
        for group in (local, other):
            # Alternate lines and branches so a long line list cannot starve branches.
            for pair in zip_longest(*group):
                for field, entry in zip(gaps, pair):
                    if entry is None:
                        continue
                    gaps[field].append(entry)
                    if len(encoded(result)) > 1500:
                        gaps[field].pop()
                        result['truncated'] = True
                        return result
    return result


def build_messages(request, requirements, target, tests, system, *, failure_evidence=(),
                   coverage_hint=None, generated_paths=(), repair=False, project_info=(), recheck_attempt=0):
    sources = dict(request.source_texts)
    path, name = target
    if path not in request.repository.source_files or path not in sources:
        raise ValueError('target not in source inventory')
    if len(sources[path].encode('utf-8')) > request.policy.max_file_bytes:
        raise ModelError('budget', 'context_budget: target module exceeds full-file proposal cap')
    scope = locate_function(sources[path], name)
    mapping = {'path': path, 'qualified_name': name, 'line': scope['line'], 'end_line': scope['end_line'],
               'classes': scope['classes'], 'decorators': scope['decorators']}
    if not requirements or any(not isinstance(r, str) or not r.strip() for r in requirements):
        raise ValueError('independent requirements required')
    if len(encoded(requirements)) > 2000 or len(encoded(scope['code'])) > 6000 or len(encoded(mapping)) > 1500:
        raise ModelError('budget', 'context_budget: mandatory target or requirements exceed cap')
    version = recheck_prompts.VERSION if recheck_attempt else PROJECT_INFO_VERSION if project_info else VERSION
    payload = {'task_id': request.task_id, 'base_revision': request.repository.revision,
               'requirements': requirements, 'context_version': version, 'target': mapping,
               'target_definition': scope['code'], 'source_sha256': hashlib.sha256(sources[path].encode()).hexdigest(),
               'imports': [], 'related_symbols': [], 'related_tests': []}
    if repair:
        payload.update(based_on_run_id=request.failed_run.run_id, snapshot_digest=request.failed_run.snapshot_digest,
                       attempt=request.attempt)
        if not failure_evidence:
            raise ValueError('current failure identity required')
        failure = encoded(sorted(failure_evidence)[0])
        payload['failure_excerpt'] = failure if len(failure) <= 2000 else failure[:1400] + '\n[truncated]\n' + failure[-400:]
    else:
        payload.update(test_prefix=request.policy.test_prefix,
                       existing_generated_paths=[p for p in request.repository.test_files if p.startswith(request.policy.test_prefix)])
    if recheck_attempt:
        system = recheck_prompts.add_guidance(request, payload, system, repair, recheck_attempt)
    audit = {'version': version, 'selected': [dict(mapping, kind='target')], 'omitted': [],
             'source_sha256': payload['source_sha256']}
    def messages(data):
        return [{'role': 'system', 'content': system}, {'role': 'user', 'content': encoded(data)}]
    def length(data):
        return sum(len(m['content']) for m in messages(data))
    if length(payload) > _PRE_HINT_LIMIT:
        raise ModelError('budget', 'context_budget: mandatory prompt exceeds cap')
    def add(field, fragment, cap):
        size = len(encoded(payload[field] + [fragment]))
        payload[field].append(fragment)
        if size > cap or length(payload) > _PRE_HINT_LIMIT:
            payload[field].pop()
            audit['omitted'].append({'path': fragment['path'], 'line': fragment['line'], 'kind': field, 'reason': 'budget'})
        else:
            audit['selected'].append({'path': fragment['path'], 'line': fragment['line'], 'kind': field})
    module = scope['tree']
    for node in module.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            text, line = _segment(sources[path], node)
            add('imports', {'path': path, 'line': line, 'content': text}, 1000)
    references = {n.id for n in ast.walk(scope['node']) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in references and node is not scope['node']:
            signature = (node.name + '(' + ast.unparse(node.args) + ')') if hasattr(node, 'args') else ('class ' + node.name)
            doc = (ast.get_docstring(node) or '').split('\n\n')[0]
            add('related_symbols', {'path': path, 'line': node.lineno, 'content': signature + '\n' + doc}, 1500)
    target_module = path.removeprefix('src/').removesuffix('.py').replace('/', '.').removesuffix('.__init__')
    candidates = []
    for test_path, text in sorted(tests):
        if test_path not in request.repository.test_files:
            raise ValueError('unapproved visible context')
        tree = ast.parse(text)
        imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        prefix = '\n'.join(ast.get_source_segment(text, n) for n in imports)
        imports_target = any(target_module in (ast.get_source_segment(text, n) or '') for n in imports)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test_'):
                calls = [n.func for n in ast.walk(node) if isinstance(n, ast.Call)]
                explicit = any((isinstance(f, ast.Name) and f.id == name.split('.')[-1]) or
                               (isinstance(f, ast.Attribute) and f.attr == name.split('.')[-1]) for f in calls)
                snippet, line = _segment(text, node, True)
                rank = (0 if test_path in generated_paths else 1, 0 if explicit else 1 if imports_target else 2, test_path, line)
                candidates.append((rank, {'path': test_path, 'line': line, 'content': prefix + '\n' + snippet}))
    for _, fragment in sorted(candidates, key=lambda item: item[0]):
        add('related_tests', fragment, 2500)
    for p in sorted(sources):
        audit['omitted'].append({'path': p, 'kind': 'remaining_module_body', 'reason': 'scope_only'})
    if project_info:
        # Keep the same reserve for A0 and B2, even when no coverage is available.
        system, payload, audit['project_info'] = attach_project_info(
            system, payload, project_info, encode=encoded, limit=_PRE_HINT_LIMIT)
    hint = _hint(coverage_hint, mapping)
    if hint is not None:
        payload['coverage_hint'] = hint
    result = messages(payload)
    audit.update(characters=sum(len(m['content']) for m in result), prompt_sha256=hashlib.sha256(encoded(result).encode()).hexdigest())
    if audit['characters'] > 16000:
        raise ModelError('budget', 'context_budget: serialized prompt exceeds cap')
    return result, audit


class ScopedGenerator:
    def __init__(self, client, target, tests, *, coverage_hint=None, generated_paths=(), project_info=(), recheck_attempt=0):
        self.client, self.target, self.tests = client, target, tests
        self.coverage_hint, self.generated_paths = coverage_hint, generated_paths
        self.project_info = project_info
        self.recheck_attempt = recheck_attempt
        self.last_completion = self.last_safe_candidate = self.context_audit = None

    def generate(self, request):
        self.last_completion = self.last_safe_candidate = self.context_audit = None
        try:
            messages, self.context_audit = build_messages(request, request.requirements, self.target, self.tests,
                SCOPED_GENERATION_SYSTEM,
                coverage_hint=self.coverage_hint, generated_paths=self.generated_paths, project_info=self.project_info,
                recheck_attempt=self.recheck_attempt)
            self.last_completion = self.client.complete(messages)
            candidate = decode_generation(self.last_completion.content)
            safe = getattr(self.client, 'ensure_safe', None)
            if safe:
                safe(candidate)
            self.last_safe_candidate = candidate
            output = validate_generation(request, candidate)
            if safe:
                safe(asdict(output))
            return output
        except ModelError as error:
            self.last_safe_candidate = self.last_completion = None
            kind = {'budget': FailureKind.BUDGET, 'environment': FailureKind.ENVIRONMENT}.get(error.kind, FailureKind.INVALID_OUTPUT)
            return GenerateOutput(request.task_id, request.repository.revision, failure=Failure(kind, str(error)))
        except GenerationProposalError as error:
            return GenerateOutput(request.task_id, request.repository.revision,
                                  failure=Failure(FailureKind.INVALID_OUTPUT, str(error)))
        except (ValueError, TypeError, SyntaxError, UnicodeError, RecursionError):
            return GenerateOutput(request.task_id, request.repository.revision,
                                  failure=Failure(FailureKind.INVALID_OUTPUT, 'invalid_context: 无法构造指定函数的测试上下文'))
