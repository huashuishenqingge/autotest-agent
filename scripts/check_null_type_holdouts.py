"""Exercise the private null/type tests in Docker."""
from scripts.check_holdouts import run_controls
from workflow.orchestrator import load_null_type_cases


# These wrong implementations each fix the most obvious symptom.
WRONG = {
    'pilot_null_type': '''def normalize_optional_text(value):
    if value is None:
        return ""
    if type(value) is not str:
        raise TypeError()
    return value.strip()
''',
    'null_preserve_falsy': '''def choose_limit(value, default):
    return default if value == None else value
''',
    'null_strict_count': '''def require_count(value):
    if not isinstance(value, int):
        raise TypeError()
    return value
''',
}


def main():
    return run_controls(load_null_type_cases, WRONG, 'p08c2')


if __name__ == '__main__':
    raise SystemExit(main())
