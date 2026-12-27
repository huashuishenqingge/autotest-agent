"""Independently check restricted handlers, propagation and explicit chaining."""
from scripts.check_holdouts import run_controls
from workflow.orchestrator import load_exception_cases


WRONG = {
    'pilot_exception': '''def parse_count(text, default=0):
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    try:
        return int(text)
    except ValueError:
        return default or 0
''',
    'exception_propagate': '''def read_setting(fetch, default):
    try:
        return fetch()
    except LookupError:
        return default
''',
    'exception_translate': '''class InvalidRecordId(Exception):
    pass


def parse_record_id(text):
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    try:
        return int(text)
    except ValueError:
        raise InvalidRecordId(text)
''',
}


def main():
    prefix = WRONG['exception_translate'].split('    except ValueError:')[0]
    errors = {
        'overbroad_handler': prefix + '''    except Exception as error:
        raise InvalidRecordId(text) from error
''',
        'unsafe_message': prefix + '''    except ValueError as exc:
        raise InvalidRecordId(f"invalid record id: {text!r}") from exc
''',
    }
    return run_controls(load_exception_cases, WRONG, 'p08c3', require_assertions=True,
                        extra={'exception_translate': errors})


if __name__ == '__main__':
    raise SystemExit(main())
