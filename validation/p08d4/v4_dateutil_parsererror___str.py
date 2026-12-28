import pytest
from dateutil.parser import ParserError


@pytest.mark.parametrize("args", [("day %d", "Monday"), ("year %s %s", 2030), ("fixed", 4), (), (42,)])
def test_standard_fallback_remains_printable(args):
    try:
        text = str(ParserError(*args))
    except (TypeError, IndexError) as exc:
        text = type(exc)
    assert text == str(ValueError(*args))


def test_valid_format_is_still_applied():
    assert str(ParserError("day %02d", 4)) == "day 04"
