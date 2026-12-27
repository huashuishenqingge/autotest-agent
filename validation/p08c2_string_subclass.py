"""Evaluator-only check for the original optional string contract."""
from app import normalize_optional_text


class Label(str):
    pass


def test_string_subclass_is_still_text():
    assert normalize_optional_text(Label('  valid  ')) == 'valid'
    assert normalize_optional_text(Label('')) == ''
