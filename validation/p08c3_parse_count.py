"""Additional evaluator-only cases for the parse_count contract."""
import pytest
from app import parse_count


def test_default_is_the_original_object():
    fallback = []
    assert parse_count("bad", fallback) is fallback
    assert fallback == []


def test_unrelated_conversion_error_is_not_swallowed():
    original = TypeError("conversion unavailable")

    class BrokenText(str):
        def __int__(self):
            raise original

    with pytest.raises(TypeError) as observed:
        parse_count(BrokenText("9"), 15)
    assert observed.value is original
