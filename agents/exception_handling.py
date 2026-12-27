"""Exception-contract tests and repairs for the controlled exception suite."""
import ast

from agents.generator import GENERATION_CONTRACT, GENERATION_HEADER, Generator
from agents.repairer import REPAIR_CONTRACT, Repairer
from workflow.state import Failure, FailureKind, GenerateOutput


def _name(node):
    return getattr(node, 'id', getattr(node, 'attr', ''))


def _checked_type(statement, binding, alternatives):
    # A tuple passed to raises alone would accept the wrong exception too.
    if not isinstance(statement, ast.Assert) or not isinstance(statement.test, ast.Compare):
        return False
    check = statement.test
    call = check.left
    return (len(check.ops) == 1 and isinstance(check.ops[0], ast.Is)
            and _name(check.comparators[0]) in alternatives
            and isinstance(call, ast.Call) and _name(call.func) == 'type' and len(call.args) == 1
            and isinstance(call.args[0], ast.Attribute) and call.args[0].attr == 'value'
            and isinstance(call.args[0].value, ast.Name) and call.args[0].value.id == binding)


_BROAD = {'Exception', 'BaseException', 'ExceptionGroup', 'BaseExceptionGroup'}
_HIDE = {'suppress', 'skip', 'xfail', 'skipif'}


def _validate_catches(text, translation=None):
    """Keep observed failures narrow. This shape check supplements Docker and the oracle."""
    tree = ast.parse(text)
    # Disallow dynamic aliases as exception specifications. A concrete local
    # subclass defined with "class ... (Exception)" is still a valid probe.
    bound = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
             and isinstance(node.ctx, ast.Store)}
    bound.update(node.arg for node in ast.walk(tree) if isinstance(node, ast.arg))
    translated = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            raise ValueError('Use explicit pytest.raises rather than except handlers')
        if isinstance(node, ast.alias) and node.name.split('.')[-1] in _HIDE | _BROAD:
            raise ValueError('Do not alias broad exceptions or suppression helpers')
        if _name(node) in _HIDE:
            raise ValueError('Suppressing or skipping failures is not allowed')
        if not isinstance(node, ast.Call) or _name(node.func) != 'raises':
            continue
        if not node.args:
            raise ValueError('Explicit exception type required')
        types = node.args[0]
        candidates = types.elts if isinstance(types, ast.Tuple) else [types]
        if not candidates or any(not isinstance(e, ast.Name) or e.id in _BROAD or e.id in bound
                                 for e in candidates):
            raise ValueError('Use concrete exception types')
        names = {_name(e) for e in candidates}
        expected = names
        if translation and names.intersection(translation):
            if names != set(translation):
                raise ValueError('The translation must distinguish both specified exception types')
            expected = {translation[1]}
            translated = True
        if isinstance(types, ast.Tuple):
            if len(candidates) != 2 or len(names) != 2 or not _checked_pair(tree, node, expected):
                raise ValueError('Compare the exact expected type immediately after observing both types')
    return translated


def _checked_pair(tree, call, names):
    for parent in ast.walk(tree):
        body = getattr(parent, 'body', None)
        if not isinstance(body, list):
            continue
        for statement, following in zip(body, body[1:]):
            if isinstance(statement, ast.With) and len(statement.items) == 1:
                item = statement.items[0]
                if item.context_expr is call and isinstance(item.optional_vars, ast.Name):
                    return _checked_type(following, item.optional_vars.id, names)
    return False


# These are public exception names from the controlled requirement, never
# inferred from a reference implementation, a holdout or a model response.
_TRANSLATIONS = {'exception_translate': ('ValueError', 'InvalidRecordId')}


class ExceptionGenerator(Generator):
    prompt_version = 'p08c3-exception-generation-v2'
    system = GENERATION_HEADER + '''Test the public functions using only independent requirements.
Cover normal results and the specified failure paths. For fallbacks, check a
nonzero caller default and identity of a mutable default. If exceptions must
propagate, use a raising callback with a fixed error instance, check the same
instance escapes and check call count. Use concrete named exception classes
directly in pytest.raises, never a variable, alias or type(...) expression.
No try/except, broad catches, suppress,
skip, xfail, mocks, unstable repr, object() or invented messages.
Do not catch unrelated errors. Use separate single-class raises for ordinary
exceptions. Keep inputs deterministic and tests compact.
''' + GENERATION_CONTRACT

    def generate(self, request, *, related_tests=()):
        translation = _TRANSLATIONS.get(request.repository.project_id)
        self.system = type(self).system
        if translation:
            source, target = translation
            self.system += f'''This task requires exception translation. Choose plain invalid
strings yourself. No custom conversion methods or constructors. For EVERY
malformed input, use this structure with the actual function and input:
    with pytest.raises(({source}, {target})) as caught:
        target_function(invalid_text)
    assert type(caught.value) is {target}
    assert isinstance(caught.value.__cause__, {source})
The type assertion must immediately follow the with block. Do not use
single-class raises for either of those two types. Check non-string inputs
separately using pytest.raises(TypeError). Import the custom class from app.
'''
        output = super().generate(request, related_tests=related_tests)
        if output.failure:
            return output
        try:
            observed = False
            for file in output.files:
                observed |= _validate_catches(file.content, translation)
            if translation and not observed:
                raise ValueError('Missing translation check')
        except (ValueError, RecursionError):
            return GenerateOutput(request.task_id, request.repository.revision,
                                  failure=Failure(FailureKind.INVALID_OUTPUT,
                                                  'Use narrow pytest.raises checks with exact type assertions for pairs'))
        return output


class ExceptionRepairer(Repairer):
    prompt_version = 'p08c3-exception-repair-v2'
    system = '''Diagnose Python exception handling against the independent requirements.
Identify the exact failing operation and which errors it is allowed to handle.
Limit try blocks and except clauses to the intended operation and exception.
Preserve caller defaults unchanged. Let unrelated failures propagate as their
original instances. When translation is required, chain from the caught
exception with "raise ... from ...". Unless the contract specifies a message,
use a fixed literal message. Never format inputs or caught exceptions while
handling an error: even str() and repr() can raise and mask the original cause.
Do not broaden catches, suppress failures,
change successful paths or replace the original cause with a new instance.
''' + REPAIR_CONTRACT

    def __init__(self, client, context, *, failure_evidence):
        super().__init__(client, context)
        if any(message.startswith('Failed: DID NOT RAISE ') for _, _, message, _ in failure_evidence):
            self.system += ('A required exception was missing. Check whether an overly broad '
                            'handler returned a fallback instead of propagating the error.\n')
