from markupsafe import Markup
import pytest


@pytest.mark.parametrize("text,sep,limit", [
    ("A|B|C", "|", 0), ("A|B|C", "|", 1), ("  bee  cat  ", None, 0),
    (" ", None, 0), ("", ",", 0), ("石::水::树", "::", -1),
])
def test_boundaries_follow_the_builtin_and_preserve_type(text, sep, limit):
    parts = Markup(text).split(sep, limit)
    assert parts == text.split(sep, limit)
    assert all(type(part) is Markup for part in parts)


def test_empty_separator_remains_invalid():
    with pytest.raises(ValueError):
        Markup("left").split("", 0)
