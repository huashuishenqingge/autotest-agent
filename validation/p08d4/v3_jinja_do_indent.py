import pytest
from jinja2.filters import do_indent
from markupsafe import Markup


@pytest.mark.parametrize("value,expected", [("", ""), ("a", "a"), ("\n", "\n"),
                                           ("a\n\nb", "a\n\n    b")])
def test_default_blank_lines(value, expected):
    assert do_indent(value) == expected


def test_explicit_options_and_safe_type():
    assert do_indent("", 3, first=True) == "   "
    result = do_indent(Markup("x\n\ny"), "->", blank=True)
    assert isinstance(result, Markup)
    assert result == "x\n->\n->y"
