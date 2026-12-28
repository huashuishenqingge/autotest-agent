import uuid
from click import UUID, BadParameter
import pytest


@pytest.mark.parametrize("number", [0, 987654321, (1 << 128) - 1])
def test_typed_and_textual_arguments(number):
    value = uuid.UUID(int=number)
    assert UUID.convert(value, None, None) is value
    assert UUID.convert(" " + str(value) + " ", None, None) == value
    assert UUID.convert(value.hex, None, None) == value


def test_invalid_input_remains_an_error():
    with pytest.raises(BadParameter):
        UUID.convert("none of these", None, None)
