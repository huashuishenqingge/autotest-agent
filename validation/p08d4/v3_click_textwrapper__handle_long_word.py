import pytest
from click.formatting import wrap_text
from click._textwrap import TextWrapper


@pytest.mark.parametrize("width", [1, 2, 3, 6])
def test_no_content_lost_or_overflow_for_long_words(width):
    text = "abcdefghijklmno"
    lines = wrap_text(text, width=width).splitlines()
    assert "".join(lines) == text
    assert lines == [text[i:i + width] for i in range(0, len(text), width)]


def test_non_breaking_mode():
    assert TextWrapper(width=2, break_long_words=False).wrap("beetle") == ["beetle"]
