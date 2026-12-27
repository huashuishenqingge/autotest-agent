"""Requirement-driven null/type prompts for the ordinary controlled workflow."""
from agents.generator import GENERATION_CONTRACT, GENERATION_HEADER, Generator
from agents.repairer import REPAIR_CONTRACT, Repairer


class NullTypeGenerator(Generator):
    prompt_version = 'p08c2-null-generation-v2'
    system = GENERATION_HEADER + '''Use only the independent requirements as the behavioral oracle.
Test the public function on normal inputs and distinguish None from legitimate
falsy inputs (0, False, empty strings and containers) as specified. Include a
distinct default where relevant. Equality alone cannot distinguish False and 0.
Only require an exact type or reject subclasses when the requirements explicitly
say so. Otherwise a string includes str subclasses. For an exact built-in int
requirement, exercise both bool and an int subclass as well as valid integers.
Use with pytest.raises(TypeError) only if TypeError is required.
Use deterministic inputs and stable IDs. Never use object() or any value with a
memory address in its repr. For identity checks, bind literals to variables
first and compare to those variables, never "is 0" or "is ''". Use a nonempty
literal list as a distinct default when arbitrary objects are allowed.
Do not infer expected behavior from the defective source or catch broad exceptions.
Keep tests concise. Import the target from its actual module.
''' + GENERATION_CONTRACT


class NullTypeRepairer(Repairer):
    prompt_version = 'p08c2-null-repair-v1'
    system = '''Diagnose and minimally repair Python null handling and type validation.
Compare each failing input to the independent contract. Distinguish absence
(None) from valid falsy values. Preserve the result's identity and type when
specified. Check whether bool and subclasses are valid before choosing an
exact type check or isinstance. Never coerce invalid inputs, add blanket
exception handling, or special-case examples to pass tests. Change only the
violated behavior and preserve any required exceptions.
''' + REPAIR_CONTRACT

    def __init__(self, client, context, *, failure_evidence):
        super().__init__(client, context)
        # Only a fixed hint can cross into the system prompt. The runner supplies
        # (class, test, message, trace) from the latest reproducible failure.
        if any(message.startswith('Failed: DID NOT RAISE ') for _, _, message, _ in failure_evidence):
            self.system += ('A required exception was not raised. Check for a missing or overly '
                            'permissive input guard against the independent requirements.\n')
